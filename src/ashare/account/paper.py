"""Paper trading account ledger, T+1/corporate-action/suspension handling, EOD settlement, and unitized NAV."""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from ashare.config import DATA_DIR, load_account_config, load_settings, now_beijing, resolve_initial_capital
from ashare.engine.intraday_sim import (
    bar_price_at_or_before,
    is_m1_day_complete,
    resolve_order_fill_from_m1,
    simulate_position_day_m1,
)
from ashare.engine.screener import (
    calc_buy_fee,
    calc_min_economic_amount,
    calc_sell_fee,
    classify_stop_exit,
    evaluate_midday_market_gates,
    is_midday_retreat_sell_confirmed,
    resolve_effective_max_positions,
    roundtrip_fee_pct,
    update_trailing_stop,
)
from ashare.engine.versioning import compute_strategy_rule_version
from ashare.sources.market import calc_limit_prices, round_half_up

DEFAULT_ACCOUNT_DIR = DATA_DIR / "paper_account"
DEFAULT_PUBLIC_TRACK_DIR = DATA_DIR / "public_track"

PUBLIC_BENCHMARK_CODES: tuple[str, ...] = ("000001", "000300", "399001", "399006", "000688")

PUBLIC_TRADES_CSV_COLUMNS: tuple[str, ...] = (
    "trade_id",
    "order_id",
    "round_id",
    "trade_date",
    "exec_time_bj",
    "known_at_bj",
    "side",
    "code",
    "name",
    "weight_shares",
    "slot_weight",
    "exec_price",
    "fee_rate_pct",
    "fee_total",
    "realized_return_pct",
    "order_status",
    "pricing_basis",
    "path_ambiguous",
    "strategy_rule_version",
    "trigger_source",
    "reason",
    "legacy_status",
)

PUBLIC_NAV_CSV_COLUMNS: tuple[str, ...] = (
    "trade_date",
    "cash_weight",
    "ledger_cash_weight",
    "frozen_cash_weight",
    "available_cash_weight",
    "market_weight",
    "exposure_pct",
    "unit_nav",
    "peak_unit_nav",
    "drawdown_pct",
    "cycle_drawdown_pct",
    "global_drawdown_pct",
    "positions_count",
    "buy_paused",
    "strategy_rule_version",
    "nav_000001",
    "excess_000001",
    "nav_000300",
    "excess_000300",
    "nav_399001",
    "excess_399001",
    "nav_399006",
    "excess_399006",
    "nav_000688",
    "excess_000688",
)

TRADES_CSV_COLUMNS: tuple[str, ...] = (
    "trade_id",
    "order_id",
    "round_id",
    "trade_date",
    "exec_time_bj",
    "known_at_bj",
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
    "fee_total",
    "net_amount",
    "realized_pnl",
    "order_status",
    "pricing_basis",
    "path_ambiguous",
    "strategy_rule_version",
    "trigger_source",
    "reason",
    "legacy_status",
)

NAV_CSV_COLUMNS: tuple[str, ...] = (
    "trade_date",
    "cash",
    "ledger_cash",
    "frozen_cash",
    "available_cash",
    "market_value",
    "total_equity",
    "exposure_pct",
    "total_units",
    "unit_nav",
    "peak_unit_nav",
    "drawdown_pct",
    "cycle_drawdown_pct",
    "global_drawdown_pct",
    "benchmark_code",
    "benchmark_nav",
    "excess_return_pct",
    "positions_count",
    "buy_paused",
    "strategy_rule_version",
)


class PaperAccountError(ValueError):
    """Raised on invalid manual sync or account state operations."""


def state_path(account_dir: Path = DEFAULT_ACCOUNT_DIR) -> Path:
    return account_dir / "state.json"


def trades_path(account_dir: Path = DEFAULT_ACCOUNT_DIR) -> Path:
    return account_dir / "trades.csv"


def nav_path(account_dir: Path = DEFAULT_ACCOUNT_DIR) -> Path:
    return account_dir / "nav_history.csv"


def journal_path(account_dir: Path = DEFAULT_ACCOUNT_DIR) -> Path:
    return account_dir / "settlement_journal.json"


def make_fill_trade_id(order_id: str, fill_index: int = 1) -> str:
    """Stable fill identifier anchored to persistent order_id so backfilling earlier fills never renumbers."""
    oid = str(order_id or "").strip()
    if not oid:
        raise ValueError("order_id 不能为空")
    idx = int(fill_index)
    if idx < 1:
        raise ValueError(f"fill_index 必须 >= 1，当前为 {fill_index}")
    return f"{oid}:F{idx:02d}"


def make_corporate_action_id(ex_date: str, code: str, action_kind: str = "DIV") -> str:
    """Independent corporate-action deduplication key."""
    return f"{str(ex_date).strip()[:10]}:{str(action_kind).strip().upper()}:{str(code).strip()[-6:]}"


def make_round_id(buy_date: str, code: str, seq: int = 1) -> str:
    """Position lifecycle ID allocated at opening from zero holdings until full closure back to zero."""
    return f"{str(buy_date).strip()[:10]}:{str(code).strip()[-6:]}:R{int(seq):02d}"


def _atomic_write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return path


def _normalize_loaded_trade_row(row: Mapping[str, Any]) -> dict[str, str]:
    out = {k: str(v if v is not None else "") for k, v in row.items()}
    side = out.get("side", "").upper()
    if side in ("BUY", "SELL"):
        has_order = bool(out.get("order_id", "").strip())
        has_round = bool(out.get("round_id", "").strip())
        if not has_order or not has_round:
            if not out.get("legacy_status", "").strip():
                out["legacy_status"] = "UNKNOWN"
    return out


def count_closed_rounds_from_trades(trades: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Count true closed position rounds (0 -> >0 -> 0) and separate execution fills, dividends, and strategy versions.

    - Split partial sells sharing the same round_id count as ONE closed round once cumulative sold >= bought.
    - Legacy rows marked UNKNOWN (missing round_id) are counted separately and NEVER fabricated into closed rounds.
    """
    rows = list(trades)
    execution_trades = 0
    dividend_rows = 0
    legacy_unknown_rows = 0
    rounds: dict[str, dict[str, Any]] = {}

    for r in rows:
        side = str(r.get("side", "")).upper().strip()
        if side == "DIVIDEND":
            dividend_rows += 1
            continue
        if side not in ("BUY", "SELL"):
            continue
        status = str(r.get("order_status", "") or "FILLED").upper().strip()
        if status and status != "FILLED":
            continue
        execution_trades += 1
        rid = str(r.get("round_id", "")).strip()
        legacy = str(r.get("legacy_status", "")).upper().strip()
        if not rid or legacy == "UNKNOWN":
            legacy_unknown_rows += 1
            continue

        qty_raw = r.get("weight_shares")
        if qty_raw in (None, ""):
            qty_raw = r.get("shares")
        try:
            qty = float(qty_raw or 0.0)
        except (TypeError, ValueError):
            qty = 0.0

        ver = str(r.get("strategy_rule_version", "")).strip() or "UNKNOWN"
        bucket = rounds.setdefault(
            rid,
            {
                "buy_qty": 0.0,
                "sell_qty": 0.0,
                "buy_count": 0,
                "sell_count": 0,
                "versions": set(),
            },
        )
        bucket["versions"].add(ver)
        if side == "BUY":
            bucket["buy_qty"] += max(qty, 0.0)
            bucket["buy_count"] += 1
        else:
            bucket["sell_qty"] += max(qty, 0.0)
            bucket["sell_count"] += 1

    closed_rounds = 0
    open_rounds = 0
    cross_version_rounds = 0
    by_version: dict[str, dict[str, int]] = {}

    for bucket in rounds.values():
        has_buy = bucket["buy_count"] > 0
        has_sell = bucket["sell_count"] > 0
        if has_buy and has_sell and (bucket["buy_qty"] <= 0 or bucket["sell_qty"] >= bucket["buy_qty"] - 1e-8):
            closed_rounds += 1
            vers = sorted(bucket["versions"])
            if len(vers) > 1:
                cross_version_rounds += 1
            else:
                v = vers[0]
                by_version.setdefault(v, {"closed_rounds": 0, "open_rounds": 0})
                by_version[v]["closed_rounds"] += 1
        elif has_buy:
            open_rounds += 1
            vers = sorted(bucket["versions"])
            if len(vers) == 1:
                v = vers[0]
                by_version.setdefault(v, {"closed_rounds": 0, "open_rounds": 0})
                by_version[v]["open_rounds"] += 1

    return {
        "total_rows": len(rows),
        "execution_trades_count": execution_trades,
        "dividend_rows_count": dividend_rows,
        "legacy_unknown_rows_count": legacy_unknown_rows,
        "closed_rounds_count": closed_rounds,
        "open_rounds_count": open_rounds,
        "cross_version_rounds": cross_version_rounds,
        "by_strategy_version": by_version,
    }


def _ensure_position_trailing_fields(pos: dict[str, Any]) -> None:
    """Migrate legacy positions missing peak_price / trailing_stage."""
    if not pos.get("peak_price") or float(pos.get("peak_price") or 0.0) <= 0:
        pos["peak_price"] = round_half_up(
            max(float(pos.get("avg_cost") or 0.0), float(pos.get("last_close") or 0.0)),
            2,
        )
    if not pos.get("trailing_stage"):
        pos["trailing_stage"] = "initial"


def _ensure_account_risk_fields(state: dict[str, Any]) -> None:
    """Migrate legacy accounts missing immutable all_time_peak_unit_nav & cooldown counters."""
    unit_nav = float(state.get("unit_nav") or 1.0)
    peak_nav = float(state.get("peak_unit_nav") or 1.0)
    all_time_peak = max(float(state.get("all_time_peak_unit_nav") or 0.0), peak_nav, unit_nav)
    state["all_time_peak_unit_nav"] = round(all_time_peak, 6)
    state["global_drawdown_pct"] = (
        round(max(0.0, (all_time_peak - unit_nav) / all_time_peak), 6) if all_time_peak > 0 else 0.0
    )
    state.setdefault("pause_trading_days", 0)
    state.setdefault("pause_events_count", 0)
    state.setdefault("resume_events_count", 0)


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
        "all_time_peak_unit_nav": 1.0,
        "current_drawdown_pct": 0.0,
        "global_drawdown_pct": 0.0,
        "buy_paused": False,
        "pause_reason": "",
        "pause_trading_days": 0,
        "pause_events_count": 0,
        "resume_events_count": 0,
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
    return _atomic_write_text(p, json.dumps(state, ensure_ascii=False, indent=2) + "\n")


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
        return [_normalize_loaded_trade_row(r) for r in csv.DictReader(fh)]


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
    tmp = p.with_name(f".{p.name}.tmp.{os.getpid()}")
    with tmp.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(TRADES_CSV_COLUMNS))
        writer.writeheader()
        for tid in order:
            r = by_id[tid]
            writer.writerow({col: r.get(col, "") for col in TRADES_CSV_COLUMNS})
    os.replace(tmp, p)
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
    tmp = p.with_name(f".{p.name}.tmp.{os.getpid()}")
    with tmp.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(NAV_CSV_COLUMNS))
        writer.writeheader()
        for td in sorted(by_date):
            r = by_date[td]
            writer.writerow({col: r.get(col, "") for col in NAV_CSV_COLUMNS})
    os.replace(tmp, p)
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
        if float(pos.get("peak_price") or 0.0) > 0:
            pos["peak_price"] = round_half_up(float(pos["peak_price"]) * ex_factor, 2)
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
    all_time_peak = max(float(state.get("all_time_peak_unit_nav") or 0.0), peak_nav, unit_nav)
    state["all_time_peak_unit_nav"] = round(all_time_peak, 6)
    state["global_drawdown_pct"] = (
        round(max(0.0, (all_time_peak - unit_nav) / all_time_peak), 6) if all_time_peak > 0 else 0.0
    )
    if update_drawdown_pause and dd_pct > max_drawdown_pause_pct and not state.get("buy_paused"):
        state["buy_paused"] = True
        state["pause_trading_days"] = 0
        state["pause_events_count"] = int(state.get("pause_events_count") or 0) + 1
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
    market_regime: Mapping[str, Any] | None = None,
    sentiment_score: float | None = None,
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
    risk_cfg = cfg.get("risk") or {}
    strategy_cfg = settings.get("strategy") or {}
    ma10_exit_enabled = bool(strategy_cfg.get("ma10_exit_enabled", True))
    max_dd_pct = float(risk_cfg.get("max_drawdown_pause_pct", 0.15))
    cooldown_days = int(risk_cfg.get("cooldown_trading_days", 10))
    resume_min_sent = float(risk_cfg.get("resume_min_sentiment", 50.0))
    resume_req_attack = bool(risk_cfg.get("resume_require_attack_regime", True))
    a_min = calc_min_economic_amount(fees_cfg)
    st_change_date = str((cfg.get("rules") or {}).get("st_limit_change_date") or "2026-07-06")
    default_bench = str((settings.get("benchmark") or {}).get("default") or "000001")
    rule_ver = str(compute_strategy_rule_version(settings, cfg)["strategy_rule_version"])

    _ensure_account_risk_fields(state)
    for pos in state.get("positions") or []:
        _ensure_position_trailing_fields(pos)
    was_paused_before_eod = bool(state.get("buy_paused", False))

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
    pending_sells_by_code: dict[str, list[dict[str, Any]]] = {}
    for o in pending_orders:
        if str(o.get("side", "")).upper() == "SELL":
            pending_sells_by_code.setdefault(str(o["code"]), []).append(o)

    # 1. Settle ALL SELLs strictly BEFORE BUYs (supports full-day m1_bars & multiple order_id sells per stock)
    remaining_positions: list[dict[str, Any]] = []
    suspended_codes: list[str] = []
    eod_high_close_by_code: dict[str, tuple[float, float]] = {}

    for pos in list(state.get("positions") or []):
        code = str(pos["code"])
        shares = int(pos["shares"])
        sellable = int(pos.get("sellable_shares", 0))
        pos_round_id = str(pos.get("round_id") or f"R:{pos.get('buy_date', target_trade_date)}:{code}")
        pos["round_id"] = pos_round_id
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
        sell_orders_for_code = list(pending_sells_by_code.get(code) or [])
        m1_bars = bar.get("m1_bars")

        sell_fills: list[dict[str, Any]] = []
        if sellable > 0 and is_m1_day_complete(m1_bars):
            sim = simulate_position_day_m1(
                m1_bars,
                sellable_shares=sellable,
                stop_loss=stop_loss,
                take_profit=take_profit,
                trailing_stage=str(pos.get("trailing_stage") or "initial"),
                pending_sell_rollover=bool(pos.get("pending_sell_rollover")),
                rollover_reason=str(pos.get("rollover_reason") or ""),
                sell_orders=sell_orders_for_code,
                limit_down=limit_down,
                limit_up=limit_up,
                slip=slip,
            )
            for f in sim["fills"]:
                sell_fills.append(
                    {
                        "order_id": str(f["order_id"]),
                        "fill_index": int(f.get("fill_index", 1)),
                        "shares": int(f["shares"]),
                        "raw_price": float(f["raw_price"]),
                        "exec_price": float(f["exec_price"]),
                        "exec_time_bj": f"{target_trade_date} {f['exec_time_bj']}",
                        "trigger_source": str(f["trigger_source"]),
                        "reason": str(f["reason"]),
                        "pricing_basis": str(f.get("pricing_basis") or "minute_sim"),
                        "path_ambiguous": bool(f.get("path_ambiguous", False)),
                    }
                )
            rem_after_m1 = int(sim["remaining_sellable_shares"])
            if sim["pending_sell_rollover_next"]:
                pos["pending_sell_rollover"] = True
                pos["rollover_reason"] = str(sim["rollover_reason_next"] or pos.get("rollover_reason") or "盘中跌停顺延")
            elif rem_after_m1 > 0 and ma10_exit_enabled and float(bar.get("ma10") or 0.0) > 0 and close_p < float(bar["ma10"]):
                ma10_v = float(bar["ma10"])
                pos["pending_sell_rollover"] = True
                pos["rollover_reason"] = (
                    f"收盘{close_p:.2f}跌破10日线{ma10_v:.2f}，封跌停顺延"
                    if closed_limit_down
                    else f"收盘{close_p:.2f}跌破10日线{ma10_v:.2f}，次日开盘集合竞价卖出"
                )
            elif rem_after_m1 == 0:
                pos["pending_sell_rollover"] = False
                pos["rollover_reason"] = ""
        elif sellable > 0:
            raw_sell_price: float | None = None
            trigger_source = ""
            sell_reason = ""
            if one_word_limit_down:
                hit_ma10_ld = ma10_exit_enabled and float(bar.get("ma10") or 0.0) > 0 and close_p < float(bar["ma10"])
                if pos.get("pending_sell_rollover") or sell_orders_for_code or (stop_loss > 0 and open_p <= stop_loss) or hit_ma10_ld:
                    pos["pending_sell_rollover"] = True
                    if not pos.get("rollover_reason"):
                        if sell_orders_for_code:
                            pos["rollover_reason"] = str(sell_orders_for_code[0].get("reason") or "卖单因一字跌停顺延")
                        elif stop_loss > 0 and open_p <= stop_loss:
                            pos["rollover_reason"] = f"一字跌停卖不出(止损{stop_loss:.2f})顺延"
                        else:
                            pos["rollover_reason"] = f"收盘{close_p:.2f}跌破10日线{float(bar['ma10']):.2f}，一字跌停顺延"
            elif pos.get("pending_sell_rollover"):
                raw_sell_price = open_p
                trigger_source = "rollover_sell"
                sell_reason = str(pos.get("rollover_reason") or "前日跌停顺延，次日开盘优先卖出")
            elif stop_loss > 0 and open_p <= stop_loss:
                raw_sell_price = open_p
                trigger_source, base_reason = classify_stop_exit(str(pos.get("trailing_stage") or "initial"), is_gap_open=True)
                sell_reason = f"{base_reason}({open_p:.2f}<=触发线{stop_loss:.2f})"
            elif take_profit > 0 and open_p >= take_profit:
                raw_sell_price = open_p
                trigger_source = "take_profit"
                sell_reason = f"高开越过止盈({open_p:.2f}>=止盈{take_profit:.2f})开盘止盈"
            elif stop_loss > 0 and low_p <= stop_loss:
                raw_sell_price = stop_loss
                trigger_source, base_reason = classify_stop_exit(str(pos.get("trailing_stage") or "initial"), is_gap_open=False)
                sell_reason = f"{base_reason}(最低{low_p:.2f}<=触发线{stop_loss:.2f})"
            elif take_profit > 0 and high_p >= take_profit:
                raw_sell_price = take_profit
                trigger_source = "take_profit"
                sell_reason = f"盘中最高{high_p:.2f}触及止盈价{take_profit:.2f}"
            elif sell_orders_for_code:
                if closed_limit_down:
                    pos["pending_sell_rollover"] = True
                    pos["rollover_reason"] = str(sell_orders_for_code[0].get("reason") or "14:30卖出挂单因收盘封死跌停顺延")
                else:
                    rem_s = sellable
                    for s_idx, so in enumerate(sell_orders_for_code, 1):
                        if rem_s <= 0:
                            break
                        raw_sh_v = so.get("shares")
                        req_sh = int(raw_sh_v) if raw_sh_v is not None else rem_s
                        if req_sh <= 0:
                            continue
                        exec_sh = min(req_sh, rem_s)
                        raw_px = float(so["ref_price"])
                        px = round_half_up(raw_px * (1.0 - slip), 2)
                        if limit_down > 0:
                            px = max(px, limit_down)
                        if limit_up > 0:
                            px = min(px, limit_up)
                        sell_fills.append(
                            {
                                "order_id": str(so.get("order_id") or f"{target_trade_date}:SELL:{code}:O{s_idx:02d}"),
                                "fill_index": s_idx,
                                "shares": exec_sh,
                                "raw_price": raw_px,
                                "exec_price": px,
                                "exec_time_bj": f"{target_trade_date} 14:32:00",
                                "trigger_source": str(so.get("source_slot") or "close_decision"),
                                "reason": str(so.get("reason") or "14:30尾盘信号卖出"),
                                "pricing_basis": "daily_approx",
                                "path_ambiguous": False,
                            }
                        )
                        rem_s -= exec_sh
            elif ma10_exit_enabled and float(bar.get("ma10") or 0.0) > 0 and close_p < float(bar["ma10"]):
                ma10_v = float(bar["ma10"])
                pos["pending_sell_rollover"] = True
                pos["rollover_reason"] = (
                    f"收盘{close_p:.2f}跌破10日线{ma10_v:.2f}，封跌停顺延"
                    if closed_limit_down
                    else f"收盘{close_p:.2f}跌破10日线{ma10_v:.2f}，次日开盘集合竞价卖出"
                )

            if raw_sell_price is not None:
                slipped = round_half_up(raw_sell_price * (1.0 - slip), 2)
                exec_price = slipped
                if limit_down > 0:
                    exec_price = max(exec_price, limit_down)
                if limit_up > 0:
                    exec_price = min(exec_price, limit_up)
                sell_fills.append(
                    {
                        "order_id": f"SYS_{trigger_source.upper()}",
                        "fill_index": 1,
                        "shares": sellable,
                        "raw_price": raw_sell_price,
                        "exec_price": exec_price,
                        "exec_time_bj": f"{target_trade_date} 09:25:00" if trigger_source == "rollover_sell" else f"{target_trade_date} 14:55:00",
                        "trigger_source": trigger_source,
                        "reason": sell_reason,
                        "pricing_basis": "daily_approx",
                        "path_ambiguous": bool(stop_loss > 0 and take_profit > 0 and low_p <= stop_loss and high_p >= take_profit),
                    }
                )

        if sell_fills:
            sold_total = 0
            multi_fills = len(sell_fills) > 1
            for f_i, sf in enumerate(sell_fills, 1):
                f_sh = int(sf["shares"])
                if f_sh <= 0:
                    continue
                exec_price = float(sf["exec_price"])
                raw_px = float(sf["raw_price"])
                gross = round_half_up(f_sh * exec_price, 2)
                fees = calc_sell_fee(gross, fees_cfg)
                net_amount = round_half_up(gross - fees["total"], 2)
                slippage_cost = round_half_up(abs(raw_px - exec_price) * f_sh, 2)
                realized_pnl = round_half_up(net_amount - float(pos["avg_cost"]) * f_sh, 2)
                state["cash"] = round_half_up(float(state["cash"]) + net_amount, 2)
                tid = (
                    f"{target_trade_date}:SELL:{code}:{sf['order_id']}:{f_i}"
                    if multi_fills
                    else f"{target_trade_date}:SELL:{code}"
                )
                trades_today.append(
                    {
                        "trade_id": tid,
                        "order_id": str(sf["order_id"]),
                        "round_id": pos_round_id,
                        "trade_date": target_trade_date,
                        "exec_time_bj": str(sf["exec_time_bj"]),
                        "known_at_bj": f"{target_trade_date} 20:30:00",
                        "side": "SELL",
                        "code": code,
                        "name": str(pos.get("name") or code),
                        "shares": f_sh,
                        "exec_price": exec_price,
                        "gross_amount": gross,
                        "commission": fees["commission"],
                        "transfer_fee": fees["transfer_fee"],
                        "stamp_duty": fees["stamp_duty"],
                        "fee_total": fees["total"],
                        "slippage_cost": slippage_cost,
                        "net_amount": net_amount,
                        "realized_pnl": realized_pnl,
                        "order_status": "FILLED",
                        "pricing_basis": str(sf["pricing_basis"]),
                        "path_ambiguous": bool(sf["path_ambiguous"]),
                        "strategy_rule_version": rule_ver,
                        "trigger_source": str(sf["trigger_source"]),
                        "reason": str(sf["reason"]),
                        "legacy_status": "current",
                    }
                )
                sold_total += f_sh
            leftover = shares - sold_total
            if leftover > 0:
                pos["shares"] = leftover
                pos["sellable_shares"] = max(0, sellable - sold_total)
                if pos["sellable_shares"] == 0:
                    pos["pending_sell_rollover"] = False
                    pos["rollover_reason"] = ""
                pos["last_close"] = round_half_up(close_p, 2)
                eod_high_close_by_code[code] = (high_p, close_p)
                remaining_positions.append(pos)
        else:
            pos["last_close"] = round_half_up(close_p, 2)
            eod_high_close_by_code[code] = (high_p, close_p)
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

        order_slot = str(order.get("source_slot") or "close_decision")
        ord_id = str(order.get("order_id") or f"{target_trade_date}:BUY:{code}:O01")
        m1_bars = bar.get("m1_bars")
        buy_pricing_basis = "daily_approx"
        buy_exec_time_bj = f"{target_trade_date} {'13:01:00' if order_slot == 'midday' else '14:32:00'}"
        if is_m1_day_complete(m1_bars):
            eff_start = str(
                order.get("effective_start_ts")
                or ("13:00:00" if order_slot == "midday" else "14:32:00")
            )
            eff_end = str(
                order.get("exec_end_ts")
                or ("13:15:00" if order_slot == "midday" else "14:56:00")
            )
            fill_res = resolve_order_fill_from_m1(
                m1_bars,
                side="BUY",
                effective_start_ts=eff_start,
                exec_end_ts=eff_end,
                order_shares=int(order.get("shares") or 0),
                max_buy_price=max_buy_price,
                limit_down=limit_down,
                limit_up=limit_up,
                slip=slip,
            )
            if fill_res["order_status"] != "FILLED":
                voided_orders.append(
                    {
                        "order_id": ord_id,
                        "code": code,
                        "order_status": fill_res["order_status"],
                        "reason": fill_res["reason"],
                    }
                )
                continue
            raw_buy_price = float(fill_res["raw_price"])
            exec_price = float(fill_res["exec_price"])
            buy_exec_time_bj = f"{target_trade_date} {fill_res['exec_time_bj']}"
            buy_pricing_basis = str(fill_res["pricing_basis"])
        else:
            sealed_limit_up = limit_up > 0 and (code in zt_set) and (
                float(bar.get("low") or close_p) >= limit_up - 1e-6 or float(order["ref_price"]) >= limit_up - 1e-6
            )
            if sealed_limit_up:
                voided_orders.append({"order_id": ord_id, "code": code, "order_status": "LIMIT_UP_LOCKED", "reason": "一字涨停或已封死涨停买不进"})
                continue

            raw_buy_price = float(order["ref_price"])
            slipped = round_half_up(raw_buy_price * (1.0 + slip), 2)
            exec_price = slipped
            if limit_up > 0:
                exec_price = min(exec_price, limit_up)
            if limit_down > 0:
                exec_price = max(exec_price, limit_down)
            if max_buy_price > 0 and exec_price > max_buy_price + 1e-6:
                voided_orders.append(
                    {"order_id": ord_id, "code": code, "reason": f"含滑点买价{exec_price:.2f}超过追高上限{max_buy_price:.2f}"}
                )
                continue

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

        init_peak = round_half_up(max(exec_price, close_p), 2)
        init_sl = float(order.get("stop_loss") or round_half_up(exec_price * 0.95, 2))
        init_tp = float(order["take_profit"]) if order.get("take_profit") is not None else 0.0
        tr_new = update_trailing_stop(
            avg_cost=avg_cost,
            peak_price=init_peak,
            current_stop_loss=init_sl,
            current_stage="initial",
            strategy_cfg=strategy_cfg,
        )
        buy_round_id = f"R:{target_trade_date}:{code}:{ord_id}"
        state["positions"].append(
            {
                "code": code,
                "name": str(order.get("name") or code),
                "board_code": str(order.get("board_code") or ""),
                "board_name": str(order.get("board_name") or ""),
                "round_id": buy_round_id,
                "strategy_rule_version": rule_ver,
                "shares": shares,
                "sellable_shares": 0,  # Strictly T+1 locked on buy date
                "avg_cost": avg_cost,
                "buy_date": target_trade_date,
                "last_close": round_half_up(close_p, 2),
                "peak_price": init_peak,
                "trailing_stage": tr_new["trailing_stage"],
                "stop_loss": tr_new["stop_loss"],
                "take_profit": init_tp,
                "abandon_rule": str(order.get("abandon_rule") or ""),
                "pending_sell_rollover": False,
                "rollover_reason": "",
            }
        )
        trades_today.append(
            {
                "trade_id": f"{target_trade_date}:BUY:{code}",
                "order_id": ord_id,
                "round_id": buy_round_id,
                "trade_date": target_trade_date,
                "exec_time_bj": buy_exec_time_bj,
                "known_at_bj": f"{target_trade_date} 20:30:00",
                "side": "BUY",
                "code": code,
                "name": str(order.get("name") or code),
                "shares": shares,
                "exec_price": exec_price,
                "gross_amount": gross,
                "commission": fees["commission"],
                "transfer_fee": fees["transfer_fee"],
                "stamp_duty": 0.0,
                "fee_total": fees["total"],
                "slippage_cost": slippage_cost,
                "net_amount": net_amount,
                "realized_pnl": 0.0,
                "order_status": "FILLED",
                "pricing_basis": buy_pricing_basis,
                "path_ambiguous": False,
                "strategy_rule_version": rule_ver,
                "trigger_source": order_slot,
                "reason": str(order.get("reason") or "14:30尾盘信号买入"),
                "legacy_status": "current",
            }
        )

    # Clear pending_orders after settlement (rollover SELLs live safely on positions)
    state["pending_orders"] = []

    # 2.5 Strictly causal EOD trailing stop ratchet for surviving positions held from BEFORE today
    for pos in state["positions"]:
        if str(pos.get("buy_date", "")) < target_trade_date and str(pos["code"]) in eod_high_close_by_code:
            hi_p, cl_p = eod_high_close_by_code[str(pos["code"])]
            pos["peak_price"] = round_half_up(
                max(float(pos.get("peak_price") or pos["avg_cost"]), hi_p, cl_p),
                2,
            )
            tr = update_trailing_stop(
                avg_cost=float(pos["avg_cost"]),
                peak_price=float(pos["peak_price"]),
                current_stop_loss=float(pos.get("stop_loss") or 0.0),
                current_stage=str(pos.get("trailing_stage") or "initial"),
                strategy_cfg=strategy_cfg,
            )
            pos["stop_loss"] = tr["stop_loss"]
            pos["trailing_stage"] = tr["trailing_stage"]

    # 3. Mark-to-market, unitized NAV, 15% drawdown pause & 10-day cooldown auto-restart
    metrics = _recompute_equity_and_nav(
        state,
        max_drawdown_pause_pct=max_dd_pct,
        update_drawdown_pause=False,
    )
    dd_pct_now = metrics["drawdown_pct"]
    unit_nav_now = metrics["unit_nav"]
    regime_str = str((market_regime or {}).get("regime") or "")
    if not was_paused_before_eod:
        if dd_pct_now > max_dd_pct:
            state["buy_paused"] = True
            state["pause_trading_days"] = 0
            state["pause_events_count"] = int(state.get("pause_events_count") or 0) + 1
            state["pause_reason"] = f"单位净值回撤{dd_pct_now*100:.2f}%超过15%红线，进入{cooldown_days}交易日冷静期"
            tid = _next_audit_trade_id(existing_trades + trades_today, target_trade_date, "RISK_PAUSE")
            trades_today.append(
                {
                    "trade_id": tid,
                    "trade_date": target_trade_date,
                    "side": "RISK_PAUSE",
                    "code": "RISK",
                    "name": "回撤熔断",
                    "shares": 0,
                    "exec_price": round(unit_nav_now, 4),
                    "gross_amount": 0.0,
                    "commission": 0.0,
                    "transfer_fee": 0.0,
                    "stamp_duty": 0.0,
                    "slippage_cost": 0.0,
                    "net_amount": 0.0,
                    "realized_pnl": 0.0,
                    "trigger_source": "risk_pause",
                    "reason": state["pause_reason"],
                }
            )
    else:
        state["pause_trading_days"] = int(state.get("pause_trading_days") or 0) + 1
        regime_ok = (not resume_req_attack) or (regime_str == "attack")
        sent_ok = (sentiment_score is not None) and (float(sentiment_score) >= resume_min_sent)
        if state["pause_trading_days"] >= cooldown_days and regime_ok and sent_ok:
            state["buy_paused"] = False
            state["pause_trading_days"] = 0
            state["pause_reason"] = ""
            state["peak_unit_nav"] = unit_nav_now
            state["current_drawdown_pct"] = 0.0
            state["unlocked_at"] = target_trade_date
            state["resume_events_count"] = int(state.get("resume_events_count") or 0) + 1
            metrics["peak_unit_nav"] = unit_nav_now
            metrics["drawdown_pct"] = 0.0
            tid = _next_audit_trade_id(existing_trades + trades_today, target_trade_date, "RISK_RESUME")
            trades_today.append(
                {
                    "trade_id": tid,
                    "trade_date": target_trade_date,
                    "side": "RISK_RESUME",
                    "code": "RISK",
                    "name": "冷静期重启",
                    "shares": 0,
                    "exec_price": round(unit_nav_now, 4),
                    "gross_amount": 0.0,
                    "commission": 0.0,
                    "transfer_fee": 0.0,
                    "stamp_duty": 0.0,
                    "slippage_cost": 0.0,
                    "net_amount": 0.0,
                    "realized_pnl": 0.0,
                    "trigger_source": "risk_resume",
                    "reason": f"冷静满{cooldown_days}交易日且大盘回归进攻期，自动重启开仓",
                }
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

    exp_pct = round((float(metrics["market_value"]) / float(metrics["total_equity"])) * 100.0, 2) if float(metrics["total_equity"]) > 0 else 0.0
    cycle_dd_pct = round(metrics["drawdown_pct"] * 100.0, 2)
    global_dd_pct = round(float(state.get("global_drawdown_pct", metrics["drawdown_pct"])) * 100.0, 2)
    nav_row = {
        "trade_date": target_trade_date,
        "cash": metrics["cash"],
        "ledger_cash": metrics["cash"],
        "frozen_cash": 0.0,
        "available_cash": metrics["cash"],
        "market_value": metrics["market_value"],
        "exposure_pct": exp_pct,
        "total_equity": metrics["total_equity"],
        "total_units": round(float(state["total_shares_units"]), 4),
        "unit_nav": round(metrics["unit_nav"], 4),
        "peak_unit_nav": round(metrics["peak_unit_nav"], 4),
        "drawdown_pct": cycle_dd_pct,
        "cycle_drawdown_pct": cycle_dd_pct,
        "global_drawdown_pct": global_dd_pct,
        "benchmark_code": default_bench,
        "benchmark_nav": round(benchmark_nav, 4),
        "excess_return_pct": excess_return_pct,
        "positions_count": len(state["positions"]),
        "buy_paused": state["buy_paused"],
        "strategy_rule_version": rule_ver,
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
    tp = round_half_up(take_profit, 2) if take_profit and take_profit > 0 else 0.0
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
        "peak_price": round_half_up(cost, 2),
        "trailing_stage": "initial",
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
    _ensure_account_risk_fields(state)
    state["buy_paused"] = False
    state["pause_reason"] = ""
    state["pause_trading_days"] = 0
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


# ==================== CAPITAL-AGNOSTIC PUBLIC VERIFICATION TRACK (1.0000 UNIT-NAV) ====================

def init_public_track_state(*, as_of_date: str) -> dict[str, Any]:
    """Initialize a capital-agnostic public strategy verification state (unit_nav=1.0000, zero RMB capital)."""
    return {
        "schema_version": 1,
        "as_of_date": as_of_date,
        "last_slot": "init",
        "last_run_id": f"{as_of_date}:init",
        "cash_weight": 1.0,
        "unit_nav": 1.0,
        "peak_unit_nav": 1.0,
        "all_time_peak_unit_nav": 1.0,
        "current_drawdown_pct": 0.0,
        "global_drawdown_pct": 0.0,
        "buy_paused": False,
        "pause_reason": "",
        "pause_trading_days": 0,
        "pause_events_count": 0,
        "resume_events_count": 0,
        "unlocked_at": None,
        "benchmark_base_closes": {},
        "positions": [],
        "pending_orders": [],
    }


def load_public_track_state(track_dir: Path = DEFAULT_PUBLIC_TRACK_DIR) -> dict[str, Any] | None:
    p = state_path(track_dir)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def save_public_track_state(state: Mapping[str, Any], track_dir: Path = DEFAULT_PUBLIC_TRACK_DIR) -> Path:
    return save_account_state(state, track_dir)


def load_or_init_public_track(
    track_dir: Path = DEFAULT_PUBLIC_TRACK_DIR,
    *,
    as_of_date: str | None = None,
) -> tuple[dict[str, Any], bool]:
    existing = load_public_track_state(track_dir)
    if existing is not None:
        return existing, False
    dt_str = as_of_date or now_beijing().strftime("%Y-%m-%d")
    return init_public_track_state(as_of_date=dt_str), True


def load_public_track_trades(track_dir: Path = DEFAULT_PUBLIC_TRACK_DIR) -> list[dict[str, str]]:
    return load_trades_csv(track_dir)


def upsert_public_track_trades(
    new_rows: Iterable[Mapping[str, Any]],
    track_dir: Path = DEFAULT_PUBLIC_TRACK_DIR,
) -> int:
    existing = load_public_track_trades(track_dir)
    by_id: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for r in existing:
        tid = str(r.get("trade_id", "")).strip()
        if tid:
            if tid not in by_id:
                order.append(tid)
            by_id[tid] = dict(r)
    for r in new_rows:
        tid = str(r.get("trade_id", "")).strip()
        if tid:
            if tid not in by_id:
                order.append(tid)
            by_id[tid] = {col: r.get(col, "") for col in PUBLIC_TRADES_CSV_COLUMNS}

    p = trades_path(track_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.tmp.{os.getpid()}")
    with tmp.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(PUBLIC_TRADES_CSV_COLUMNS))
        writer.writeheader()
        for tid in order:
            row = by_id[tid]
            writer.writerow({col: row.get(col, "") for col in PUBLIC_TRADES_CSV_COLUMNS})
    os.replace(tmp, p)
    return len(order)


def load_public_track_nav(track_dir: Path = DEFAULT_PUBLIC_TRACK_DIR) -> list[dict[str, str]]:
    return load_nav_csv(track_dir)


def upsert_public_track_nav(
    row: Mapping[str, Any],
    track_dir: Path = DEFAULT_PUBLIC_TRACK_DIR,
) -> int:
    existing = load_public_track_nav(track_dir)
    by_date: dict[str, dict[str, Any]] = {}
    for r in existing:
        td = str(r.get("trade_date", "")).strip()
        if td:
            by_date[td] = dict(r)
    td_new = str(row.get("trade_date", "")).strip()
    if td_new:
        by_date[td_new] = {col: row.get(col, "") for col in PUBLIC_NAV_CSV_COLUMNS}

    p = nav_path(track_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.tmp.{os.getpid()}")
    with tmp.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(PUBLIC_NAV_CSV_COLUMNS))
        writer.writeheader()
        for td in sorted(by_date):
            r = by_date[td]
            writer.writerow({col: r.get(col, "") for col in PUBLIC_NAV_CSV_COLUMNS})
    os.replace(tmp, p)
    return len(by_date)


def commit_settlement_atomically(
    account_dir: Path,
    *,
    batch_id: str,
    state: Mapping[str, Any],
    new_trades: Iterable[Mapping[str, Any]] = (),
    nav_row: Mapping[str, Any] | None = None,
    is_public_track: bool = True,
    _fail_after_trades: bool = False,
) -> dict[str, Any]:
    """Write-ahead journaled atomic commit for trades + nav + state so mid-crash recovery is exact & idempotent."""
    trades_list = [dict(r) for r in new_trades]
    nav_dict = dict(nav_row) if nav_row is not None else None
    state_dict = dict(state)
    jp = journal_path(account_dir)

    journal_obj = {
        "schema_version": 1,
        "status": "PREPARED",
        "batch_id": str(batch_id),
        "is_public_track": bool(is_public_track),
        "state": state_dict,
        "new_trades": trades_list,
        "nav_row": nav_dict,
    }
    _atomic_write_text(jp, json.dumps(journal_obj, ensure_ascii=False, indent=2) + "\n")

    if trades_list:
        if is_public_track:
            upsert_public_track_trades(trades_list, account_dir)
        else:
            upsert_trades_csv(trades_list, account_dir)

    if _fail_after_trades:
        raise RuntimeError("SIMULATED_CRASH: interrupted after trades.csv before state.json update")

    if nav_dict is not None:
        if is_public_track:
            upsert_public_track_nav(nav_dict, account_dir)
        else:
            upsert_nav_csv(nav_dict, account_dir)

    save_account_state(state_dict, account_dir)
    journal_obj["status"] = "COMMITTED"
    _atomic_write_text(jp, json.dumps(journal_obj, ensure_ascii=False, indent=2) + "\n")
    return {"committed": True, "batch_id": str(batch_id)}


def recover_interrupted_settlement(account_dir: Path) -> dict[str, Any]:
    """Replay any unfinished PREPARED settlement journal idempotently to restore exact state/trades/nav consistency."""
    jp = journal_path(account_dir)
    if not jp.exists():
        return {"recovered": False, "batch_id": ""}
    doc = json.loads(jp.read_text(encoding="utf-8"))
    if str(doc.get("status", "")).upper() != "PREPARED":
        return {"recovered": False, "batch_id": str(doc.get("batch_id", ""))}

    is_pub = bool(doc.get("is_public_track", True))
    trades_list = list(doc.get("new_trades") or [])
    nav_dict = doc.get("nav_row")
    state_dict = doc.get("state") or {}

    if trades_list:
        if is_pub:
            upsert_public_track_trades(trades_list, account_dir)
        else:
            upsert_trades_csv(trades_list, account_dir)
    if nav_dict is not None:
        if is_pub:
            upsert_public_track_nav(nav_dict, account_dir)
        else:
            upsert_nav_csv(nav_dict, account_dir)
    save_account_state(state_dict, account_dir)

    doc["status"] = "COMMITTED"
    _atomic_write_text(jp, json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
    return {"recovered": True, "batch_id": str(doc.get("batch_id", ""))}


def apply_public_t_plus_one_unlock(state: dict[str, Any], target_trade_date: str) -> None:
    for pos in state.get("positions") or []:
        if str(pos.get("buy_date", "")) < target_trade_date:
            pos["sellable"] = True


def set_public_pending_orders(
    state: dict[str, Any],
    orders: list[dict[str, Any]],
    *,
    target_trade_date: str,
    source_slot: str = "close_decision",
) -> None:
    kept = [
        o
        for o in (state.get("pending_orders") or [])
        if not (
            str(o.get("trade_date", "")) == target_trade_date
            and str(o.get("source_slot") or "close_decision") == source_slot
        )
    ]
    for o in orders:
        rec = dict(o)
        rec.setdefault("source_slot", source_slot)
        kept.append(rec)
    state["pending_orders"] = kept
    state["as_of_date"] = target_trade_date
    state["last_slot"] = source_slot
    state["last_run_id"] = f"{target_trade_date}:{source_slot}"


def _apply_public_corporate_actions(
    state: dict[str, Any],
    *,
    target_trade_date: str,
    position_prev_closes: Mapping[str, float],
    dividend_events_by_code: Mapping[str, list[dict[str, Any]]] | None = None,
    dividend_fetcher: Callable[[str], list[dict[str, Any]]] | None = None,
    existing_trades: Iterable[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    audit_rows: list[dict[str, Any]] = []
    all_existing = list(existing_trades)

    for pos in state.get("positions") or []:
        code = str(pos["code"])
        if str(pos.get("last_ex_div_date") or "") == target_trade_date:
            continue
        last_close = float(pos.get("last_close") or 0.0)
        prev_close = float(position_prev_closes.get(code) or 0.0)

        events: list[dict[str, Any]] = []
        if dividend_events_by_code is not None and code in dividend_events_by_code:
            events = list(dividend_events_by_code[code])
        elif dividend_fetcher is not None and last_close > 0 and prev_close > 0 and abs(prev_close - last_close) > 0.005:
            try:
                events = list(dividend_fetcher(code))
            except Exception:  # noqa: BLE001
                events = []

        matched = next((ev for ev in events if str(ev.get("ex_dividend_date", "")) == target_trade_date), None)
        has_gap = last_close > 0 and prev_close > 0 and (last_close - prev_close) > 0.005
        if matched is None and not has_gap:
            continue

        old_wshares = float(pos.get("weight_shares") or 0.0)
        if old_wshares <= 0:
            continue

        if matched is not None:
            cash_per_share = float(matched.get("cash_div_per_share") or 0.0)
            stock_per_share = float(matched.get("stock_div_per_share") or 0.0)
            cash_div_weight = old_wshares * cash_per_share
            new_wshares = old_wshares * (1.0 + stock_per_share)
            if prev_close > 0 and last_close > 0:
                ex_factor = prev_close / last_close
            else:
                ex_factor = 1.0 / (1.0 + stock_per_share) if (1.0 + stock_per_share) > 0 else 1.0
            reason = f"公开验证账除权调整(每股派{cash_per_share:.4f}元, 送转{stock_per_share:.4f}股)"
        else:
            ex_factor = prev_close / last_close
            if not (0.05 <= ex_factor < 1.0):
                continue
            cash_div_weight = old_wshares * (last_close - prev_close)
            new_wshares = old_wshares
            reason = f"公开验证账除权缺口兜底({last_close:.2f}->{prev_close:.2f})"

        state["cash_weight"] = round(float(state["cash_weight"]) + cash_div_weight, 8)
        pos["weight_shares"] = round(new_wshares, 8)
        pos["avg_cost"] = round(max(0.01, (float(pos["avg_cost"]) * old_wshares - cash_div_weight) / max(new_wshares, 1e-9)), 6)
        if float(pos.get("stop_loss") or 0.0) > 0:
            pos["stop_loss"] = round_half_up(float(pos["stop_loss"]) * ex_factor, 2)
        if float(pos.get("take_profit") or 0.0) > 0:
            pos["take_profit"] = round_half_up(float(pos["take_profit"]) * ex_factor, 2)
        if float(pos.get("peak_price") or 0.0) > 0:
            pos["peak_price"] = round_half_up(float(pos["peak_price"]) * ex_factor, 2)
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
                "slot_weight": round(cash_div_weight, 6),
                "exec_price": round_half_up(prev_close if prev_close > 0 else last_close, 2),
                "fee_rate_pct": 0.0,
                "realized_return_pct": 0.0,
                "trigger_source": "dividend",
                "reason": reason,
            }
        )

    return audit_rows


def select_public_track_orders(
    *,
    state: Mapping[str, Any],
    target_trade_date: str,
    now_time_bj: str,
    sentiment: Mapping[str, Any],
    public_candidates: list[dict[str, Any]],
    board_lookup: Mapping[str, Mapping[str, Any]],
    live_position_quotes: Mapping[str, Mapping[str, Any]],
    account_cfg: Mapping[str, Any],
    settings_cfg: Mapping[str, Any],
    market_regime: Mapping[str, Any] | None = None,
    force: bool = False,
    slot: str = "close_decision",
) -> dict[str, Any]:
    """Select 11:35 midday or 14:30 close_decision SELL & BUY orders for capital-agnostic public_track (Top 5 cap)."""
    is_midday = slot == "midday"
    strategy_cfg = settings_cfg.get("strategy") or {}
    site_cfg = settings_cfg.get("site") or {}
    filters_cfg = settings_cfg.get("filters") or {}
    slot_cfg = (settings_cfg.get("slots") or {}).get(slot) or {}
    buy_cutoff = str(slot_cfg.get("confirm_cutoff_bj") or slot_cfg.get("buy_cutoff_bj") or ("12:55:00" if is_midday else "14:45:00"))
    sell_cutoff = str(slot_cfg.get("sell_cutoff_bj") or ("13:05:00" if is_midday else "14:54:00"))
    exec_start_default = str(slot_cfg.get("exec_start_bj") or ("13:00:00" if is_midday else "14:30:00"))
    exec_end_default = str(slot_cfg.get("exec_end_bj") or ("13:15:00" if is_midday else "14:56:00"))
    pub_buf_sec = int(slot_cfg.get("public_exec_buffer_sec", 120))
    midday_known_cutoff = str(slot_cfg.get("midday_known_cutoff_bj") or "14:25:00")
    buy_cutoff_hit = (not force) and (str(now_time_bj).strip()[:8] > buy_cutoff)
    sell_cutoff_hit = (not force) and (str(now_time_bj).strip()[:8] > sell_cutoff)

    max_positions = int(site_cfg.get("public_track_max_positions", 2))
    slot_weight = float(site_cfg.get("public_track_slot_weight", 0.50))
    pick_cap = int(filters_cfg.get("pick_count_max", 5))
    risk_cfg = account_cfg.get("risk") or {}
    max_dd_pct = float(risk_cfg.get("max_drawdown_pause_pct", 0.15))

    def _order_still_active_and_frozen(o: Mapping[str, Any]) -> bool:
        """Knowledge-time blindness guard: unconfirmed earlier orders stay frozen until known_at_bj <= cutoff."""
        raw_known = str(o.get("known_at_bj") or "").strip()
        if " " in raw_known:
            known_at = raw_known.split()[-1][:8]
        elif "T" in raw_known:
            known_at = raw_known.split("T")[-1][:8]
        else:
            known_at = raw_known[:8]
        if known_at and known_at <= midday_known_cutoff:
            known_st = str(o.get("known_status") or o.get("actual_outcome_hidden") or "").upper().strip()
            if known_st and known_st not in ("PENDING", "PENDING_UNCONFIRMED", "FILLED"):
                return False
        return True

    positions = list(state.get("positions") or [])
    other_pending = [
        o
        for o in (state.get("pending_orders") or [])
        if str(o.get("trade_date", "")) == target_trade_date
        and str(o.get("source_slot") or "close_decision") != slot
        and _order_still_active_and_frozen(o)
    ]
    pending_sell_codes = {str(o["code"]) for o in other_pending if str(o.get("side", "")).upper() == "SELL"}
    pending_buy_orders = [o for o in other_pending if str(o.get("side", "")).upper() == "BUY"]

    ledger_cash_w = float(state.get("cash_weight", 1.0))
    peak_nav = float(state.get("peak_unit_nav", 1.0))

    live_mv_w = 0.0
    sell_signals: list[dict[str, Any]] = []
    for pos in positions:
        code = str(pos["code"])
        q = live_position_quotes.get(code) or {}
        suspended = bool(q.get("suspended", False))
        live_px = float(pos.get("last_close") or pos["avg_cost"]) if suspended else float(q.get("price") or pos.get("last_close") or pos["avg_cost"])
        live_mv_w += float(pos.get("weight_shares") or 0.0) * live_px

        if not pos.get("sellable") or suspended or sell_cutoff_hit or code in pending_sell_codes:
            continue
        stop_loss = float(pos.get("stop_loss") or 0.0)
        take_profit = float(pos.get("take_profit") or 0.0)
        stage = str(pos.get("trailing_stage") or "initial")
        ma10_q = float(q.get("ma10") or 0.0)
        ma10_enabled = bool(strategy_cfg.get("ma10_exit_enabled", True))
        sell_reason = ""
        action_label = "卖出"
        if stop_loss > 0 and live_px <= stop_loss:
            if stage in ("trailing_1", "trailing_2"):
                action_label = "移动止盈"
                sell_reason = f"现价{live_px:.2f}触发移动止盈线{stop_loss:.2f}"
            elif stage == "breakeven":
                action_label = "保本离场"
                sell_reason = f"现价{live_px:.2f}触发保本线{stop_loss:.2f}"
            else:
                action_label = "止损"
                sell_reason = f"现价{live_px:.2f}跌破止损价{stop_loss:.2f}"
        elif take_profit > 0 and live_px >= take_profit:
            sell_reason = f"现价{live_px:.2f}达到止盈价{take_profit:.2f}"
            action_label = "止盈"
        elif (not is_midday) and ma10_enabled and ma10_q > 0 and live_px < ma10_q:
            sell_reason = f"现价{live_px:.2f}跌破10日线{ma10_q:.2f}"
            action_label = "破10日线"
        else:
            bk = str(pos.get("board_code") or "").strip()
            if bk and bk in board_lookup:
                binfo = board_lookup[bk]
                board_weak = binfo.get("stage") == "退潮" or (
                    not binfo.get("in_top20", True) and float(binfo.get("excess_pct", 0.0)) < -0.5
                )
                if board_weak and (not is_midday or is_midday_retreat_sell_confirmed(q)):
                    if binfo.get("stage") == "退潮":
                        sell_reason = f"所属板块{binfo['board_name']}转入退潮" + ("且个股走弱" if is_midday else "")
                    else:
                        sell_reason = f"所属板块{binfo['board_name']}跌出前20且跑输大盘{binfo['excess_pct']:.1f}%"

        if sell_reason:
            sell_signals.append(
                {
                    "order_id": f"{target_trade_date}:SELL:{code}",
                    "trade_date": target_trade_date,
                    "source_slot": slot,
                    "signal_time_bj": now_time_bj,
                    "side": "SELL",
                    "action_label": action_label,
                    "code": code,
                    "name": str(pos.get("name") or code),
                    "board_code": str(pos.get("board_code") or ""),
                    "board_name": str(pos.get("board_name") or ""),
                    "slot_weight": 0.0,
                    "score": 0.0,
                    "ma5": 0.0,
                    "ref_price": round_half_up(live_px, 2),
                    "max_buy_price": 0.0,
                    "stop_loss": stop_loss,
                    "take_profit": take_profit,
                    "reason": sell_reason,
                }
            )

    # Ledger NAV strictly uses ledger_cash_w + settled positions MV (freezing cash causes 0% drawdown!)
    live_nav = round(ledger_cash_w + live_mv_w, 6)
    eff_peak = max(peak_nav, live_nav)
    live_dd = max(0.0, (eff_peak - live_nav) / eff_peak) if eff_peak > 0 else 0.0
    live_buy_paused = bool(state.get("buy_paused", False)) or (live_dd > max_dd_pct)

    regime_str = str((market_regime or {}).get("regime") or "attack")
    reg_eff = resolve_effective_max_positions(
        base_max_positions=max_positions,
        regime=regime_str,
        live_cycle_dd=live_dd,
        buy_paused=bool(state.get("buy_paused", False)),
        drawdown_mode="cooldown",
        risk_cfg=risk_cfg,
    )
    eff_max_positions = int(reg_eff["effective_max_positions"])
    defensive_single_cap = float(risk_cfg.get("defensive_max_single_position_pct", 0.50))
    defensive_total_cap = float(risk_cfg.get("defensive_max_total_exposure_pct", 0.50))
    eff_slot_weight = min(slot_weight, defensive_single_cap) if reg_eff["defensive_single_slot"] else slot_weight
    max_total_exp_w = live_nav * (defensive_total_cap if reg_eff["defensive_single_slot"] else 1.0)
    slots_left = max(eff_max_positions - len(positions) - len(pending_buy_orders), 0)
    frozen_cash_w = sum(live_nav * float(o.get("slot_weight") or slot_weight) for o in pending_buy_orders)
    available_cash_w = max(0.0, ledger_cash_w - frozen_cash_w)
    exposure_room_w = max(0.0, max_total_exp_w - live_mv_w - frozen_cash_w)
    effective_alloc_room_w = min(available_cash_w, exposure_room_w)

    blocked: list[str] = []
    if live_buy_paused:
        if bool(state.get("buy_paused", False)):
            blocked.append(f"公开验证账处于15%回撤冷静期(已冷静{int(state.get('pause_trading_days') or 0)}/10交易日)")
        else:
            blocked.append(f"公开验证账回撤{live_dd*100:.1f}%超15%熔断")
    elif eff_max_positions <= 0 and reg_eff["blocked_reason"]:
        blocked.append(reg_eff["blocked_reason"])
    elif slots_left <= 0:
        blocked.append(f"公开验证账已满仓({len(positions) + len(pending_buy_orders)}/{eff_max_positions}只)")
    if buy_cutoff_hit:
        blocked.append(f"已超过{'午盘' if is_midday else '尾盘'}买入截止线({buy_cutoff})")

    if is_midday:
        mg = evaluate_midday_market_gates(sentiment, strategy_cfg)
        if not mg["market_ok"]:
            blocked.extend(mg["blocked_reasons"])
    else:
        sent_score = sentiment.get("score")
        sent_min = float(strategy_cfg.get("sentiment_buy_min", 45))
        sent_max = float(strategy_cfg.get("sentiment_buy_max", 82))
        if sent_score is None or not (sent_min <= float(sent_score) <= sent_max):
            blocked.append(f"大盘情绪{sent_score}不在开仓区间[{sent_min:.0f}, {sent_max:.0f}]")

    held_codes = {str(p["code"]) for p in positions} | {str(o["code"]) for o in pending_buy_orders}
    occupied_boards = {
        str(p.get("board_code") or "").strip() for p in positions if str(p.get("board_code") or "").strip()
    } | {
        str(o.get("board_code") or "").strip() for o in pending_buy_orders if str(o.get("board_code") or "").strip()
    }
    buy_signals: list[dict[str, Any]] = []

    if not blocked and slots_left > 0 and effective_alloc_room_w > 1e-4:
        # Compute deterministic assumed-latency effective_start_ts from compute_done_time + buffer
        now_s = str(now_time_bj).strip()[:8]
        parts_t = now_s.split(":")
        now_sec = (int(parts_t[0]) * 3600 + int(parts_t[1]) * 60 + (int(parts_t[2]) if len(parts_t) > 2 else 0)) if len(parts_t) >= 2 and parts_t[0].isdigit() else 0
        eff_sec = now_sec + pub_buf_sec
        buf_ts = f"{eff_sec // 3600:02d}:{(eff_sec % 3600) // 60:02d}:{eff_sec % 60:02d}"
        eff_start_ts = max(exec_start_default, buf_ts)

        # Strictly cap candidate pool to Top 5 (pick_count_max)
        for cand in public_candidates[:pick_cap]:
            if len(buy_signals) >= slots_left or effective_alloc_room_w <= 1e-4:
                break
            code = str(cand["code"])
            bk = str(cand.get("board_code") or "").strip()
            if not cand.get("qualifies_public_rules", False):
                continue
            if code in held_codes or (bk and bk in occupied_boards):
                continue
            alloc_w = min(live_nav * eff_slot_weight, effective_alloc_room_w)
            eff_w_ratio = round(alloc_w / live_nav, 4) if live_nav > 0 else eff_slot_weight
            if eff_w_ratio <= 1e-4:
                continue
            buy_signals.append(
                {
                    "order_id": f"{target_trade_date}:BUY:{code}:O01",
                    "trade_date": target_trade_date,
                    "source_slot": slot,
                    "signal_time_bj": now_time_bj,
                    "compute_done_time_bj": now_time_bj,
                    "effective_start_ts": eff_start_ts,
                    "exec_end_ts": exec_end_default,
                    "public_exec_basis": "assumed_latency_sim",
                    "side": "BUY",
                    "code": code,
                    "name": str(cand.get("name") or code),
                    "board_code": bk,
                    "board_name": str(cand.get("board_name") or ""),
                    "slot_weight": eff_w_ratio,
                    "score": float(cand.get("score") or 0.0),
                    "ma5": float(cand.get("ma5") or 0.0),
                    "ref_price": round_half_up(float(cand["ref_price"]), 2),
                    "max_buy_price": float(cand["max_buy_price"]),
                    "stop_loss": float(cand["stop_loss"]),
                    "take_profit": float(cand.get("take_profit") or 0.0),
                    "breakeven_trigger_price": float(cand.get("breakeven_trigger_price") or round_half_up(float(cand["ref_price"]) * 1.06, 2)),
                    "abandon_rule": str(cand.get("abandon_rule") or ""),
                    "reason": str(cand.get("reason") or ""),
                }
            )
            effective_alloc_room_w = max(0.0, effective_alloc_room_w - alloc_w)
            available_cash_w = max(0.0, available_cash_w - alloc_w)
            if bk:
                occupied_boards.add(bk)

    return {
        "buy_signals": buy_signals,
        "sell_signals": sell_signals,
        "buy_blocked_reasons": blocked,
        "buy_cutoff_hit": buy_cutoff_hit,
        "sell_cutoff_hit": sell_cutoff_hit,
        "live_unit_nav": round(live_nav, 4),
        "live_drawdown_pct": round(live_dd, 4),
        "live_buy_paused": live_buy_paused,
        "effective_max_positions": eff_max_positions,
        "defensive_single_slot": bool(reg_eff["defensive_single_slot"]),
    }


def settle_public_verification_track(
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
    track_dir: Path | None = None,
    market_regime: Mapping[str, Any] | None = None,
    sentiment_score: float | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Settle capital-agnostic 1.0000 unit-NAV public verification track with proportional fees & 5 benchmarks."""
    if not force and str(state.get("last_run_id", "")) == f"{target_trade_date}:afterhours":
        return {
            "skipped_idempotent": True,
            "trades_today": [],
            "voided_orders": [],
            "suspended_codes": [],
            "benchmarks": {},
            "nav_row": None,
            "state": state,
        }

    cfg = account_cfg if account_cfg is not None else load_account_config()
    settings = settings_cfg if settings_cfg is not None else load_settings()
    fees_cfg = cfg["fees"]
    site_cfg = settings.get("site") or {}
    r_c = float(fees_cfg.get("commission_rate", 0.0005))
    r_t = float(fees_cfg.get("transfer_fee_rate", 0.00001))
    r_s = float(fees_cfg.get("sell_stamp_duty_rate", 0.0005))
    slip = float(fees_cfg.get("slippage_one_way_pct", 0.0010))
    buy_fee_rate = r_c + r_t
    sell_fee_rate = r_c + r_t + r_s

    max_positions = int(site_cfg.get("public_track_max_positions", 2))
    default_slot_weight = float(site_cfg.get("public_track_slot_weight", 0.50))
    risk_cfg = cfg.get("risk") or {}
    strategy_cfg = settings.get("strategy") or {}
    ma10_exit_enabled = bool(strategy_cfg.get("ma10_exit_enabled", True))
    max_dd_pct = float(risk_cfg.get("max_drawdown_pause_pct", 0.15))
    cooldown_days = int(risk_cfg.get("cooldown_trading_days", 10))
    resume_min_sent = float(risk_cfg.get("resume_min_sentiment", 50.0))
    resume_req_attack = bool(risk_cfg.get("resume_require_attack_regime", True))
    st_change_date = str((cfg.get("rules") or {}).get("st_limit_change_date") or "2026-07-06")

    _ensure_account_risk_fields(state)
    for pos in state.get("positions") or []:
        _ensure_position_trailing_fields(pos)
    was_paused_before_eod = bool(state.get("buy_paused", False))

    existing_trades = load_public_track_trades(track_dir) if track_dir is not None else []
    zt_set = {str(c).strip() for c in zt_codes if c}

    apply_public_t_plus_one_unlock(state, target_trade_date)

    pos_prev_closes: dict[str, float] = {}
    for pos in state.get("positions") or []:
        code = str(pos["code"])
        bar = daily_bars_by_code.get(code)
        if bar and float(bar.get("prev_close") or 0.0) > 0:
            pos_prev_closes[code] = float(bar["prev_close"])

    trades_today: list[dict[str, Any]] = []
    div_rows = _apply_public_corporate_actions(
        state,
        target_trade_date=target_trade_date,
        position_prev_closes=pos_prev_closes,
        dividend_events_by_code=dividend_events_by_code,
        dividend_fetcher=dividend_fetcher,
        existing_trades=existing_trades,
    )
    trades_today.extend(div_rows)

    strategy_ver = compute_strategy_rule_version(settings, cfg)["strategy_rule_version"]
    pending_orders = list(state.get("pending_orders") or [])
    pending_sells_by_code: dict[str, list[dict[str, Any]]] = {}
    for o in sorted(
        (x for x in pending_orders if str(x.get("side", "")).upper() == "SELL"),
        key=lambda x: (
            str(x.get("effective_start_ts") or ("13:00:00" if str(x.get("source_slot") or "close_decision") == "midday" else "14:30:00")),
            str(x.get("order_id") or ""),
        ),
    ):
        pending_sells_by_code.setdefault(str(o["code"]), []).append(o)

    voided_orders: list[dict[str, Any]] = []
    same_day_buys: list[dict[str, Any]] = []
    for o in pending_orders:
        if str(o.get("side", "")).upper() != "BUY":
            continue
        o_date = str(o.get("trade_date", "") or "")
        if o_date and o_date != target_trade_date:
            voided_orders.append(
                {"order_id": o.get("order_id"), "code": str(o.get("code", "")), "order_status": "EXPIRED", "reason": f"前日({o_date})未结算挂单已过期作废"}
            )
        else:
            same_day_buys.append(o)

    # Chronological intraday event list: (exec_hhmm, side_priority[0=SELL,1=BUY], tie_key, payload)
    suspended_codes: list[str] = []
    eod_high_close_by_code: dict[str, tuple[float, float]] = {}
    pos_by_code: dict[str, dict[str, Any]] = {str(p["code"]): p for p in list(state.get("positions") or [])}
    pos_order_codes: list[str] = [str(p["code"]) for p in list(state.get("positions") or [])]
    intraday_events: list[tuple[str, int, tuple[Any, ...], dict[str, Any]]] = []

    # Step 1: Resolve all position sell events chronologically (m1 minute_sim when complete; daily_approx otherwise)
    for code in pos_order_codes:
        pos = pos_by_code[code]
        bar = daily_bars_by_code.get(code)
        is_suspended = (
            bar is None
            or bool(bar.get("suspended"))
            or (float(bar.get("volume_lots") or 0.0) <= 0 and float(bar.get("amount_yuan") or 0.0) <= 0)
        )
        if is_suspended:
            suspended_codes.append(code)
            continue

        open_p = float(bar["open"])
        high_p = float(bar["high"])
        low_p = float(bar["low"])
        close_p = float(bar["close"])
        prev_close = float(bar.get("prev_close") or pos.get("last_close") or open_p)
        limit_down, limit_up = calc_limit_prices(prev_close, code, is_st=False, trade_date=target_trade_date, st_change_date=st_change_date)
        one_word_limit_down = limit_down > 0 and high_p <= limit_down + 1e-6
        closed_limit_down = limit_down > 0 and close_p <= limit_down + 1e-6
        stop_loss = float(pos.get("stop_loss") or 0.0)
        take_profit = float(pos.get("take_profit") or 0.0)
        sell_orders_for_code = pending_sells_by_code.get(code) or []
        m1_bars = bar.get("m1_bars")

        if pos.get("sellable") and is_m1_day_complete(m1_bars):
            sim = simulate_position_day_m1(
                m1_bars,
                stop_loss=stop_loss,
                take_profit=take_profit,
                sellable_shares=100,
                pending_sell_rollover=bool(pos.get("pending_sell_rollover")),
                sell_orders=[
                    {
                        "order_id": str(so.get("order_id") or f"{target_trade_date}:SELL:{code}:O01"),
                        "source_slot": str(so.get("source_slot") or "close_decision"),
                        "effective_start_ts": str(so.get("effective_start_ts") or ("13:00:00" if str(so.get("source_slot")) == "midday" else "14:30:00")),
                        "exec_end_ts": str(so.get("exec_end_ts") or ("13:15:00" if str(so.get("source_slot")) == "midday" else "14:56:00")),
                        "shares": 100,
                        "reason": str(so.get("reason") or "盘中信号卖出"),
                    }
                    for so in sell_orders_for_code
                ],
                limit_down=limit_down,
                limit_up=limit_up,
                slip=slip,
                trailing_stage=str(pos.get("trailing_stage") or "initial"),
                rollover_reason=str(pos.get("rollover_reason") or ""),
            )
            if sim["fills"]:
                f0 = sim["fills"][0]
                intraday_events.append(
                    (
                        str(f0["exec_hhmm"]),
                        0,
                        (code, str(f0["order_id"])),
                        {
                            "kind": "SELL",
                            "code": code,
                            "order_id": str(f0["order_id"]),
                            "fill_index": int(f0["fill_index"]),
                            "exec_hhmm": str(f0["exec_hhmm"]),
                            "exec_time_bj": str(f0["exec_time_bj"]),
                            "exec_price": float(f0["exec_price"]),
                            "trigger_source": str(f0["trigger_source"]),
                            "reason": str(f0["reason"]),
                            "pricing_basis": "minute_sim",
                            "path_ambiguous": bool(f0.get("path_ambiguous", False)),
                        },
                    )
                )
            elif sim["pending_sell_rollover_next"]:
                pos["pending_sell_rollover"] = True
                pos["rollover_reason"] = sim["rollover_reason_next"]
        elif pos.get("sellable"):
            sell_order = sell_orders_for_code[0] if sell_orders_for_code else None
            raw_sell_price: float | None = None
            trigger_source = ""
            sell_reason = ""
            exec_hhmm = "1500"
            exec_time_bj = "15:00:00"
            ord_id = str(sell_order.get("order_id") if sell_order else f"{target_trade_date}:SELL:{code}:SYS")
            if one_word_limit_down:
                hit_ma10_ld = ma10_exit_enabled and float(bar.get("ma10") or 0.0) > 0 and close_p < float(bar["ma10"])
                if pos.get("pending_sell_rollover") or sell_order is not None or (stop_loss > 0 and open_p <= stop_loss) or hit_ma10_ld:
                    pos["pending_sell_rollover"] = True
                    if not pos.get("rollover_reason"):
                        if sell_order:
                            pos["rollover_reason"] = str(sell_order["reason"])
                        elif stop_loss > 0 and open_p <= stop_loss:
                            pos["rollover_reason"] = f"一字跌停卖不出(止损{stop_loss:.2f})顺延"
                        else:
                            pos["rollover_reason"] = f"收盘{close_p:.2f}跌破10日线{float(bar['ma10']):.2f}，一字跌停顺延"
            elif pos.get("pending_sell_rollover"):
                raw_sell_price = open_p
                trigger_source = "rollover_sell"
                sell_reason = str(pos.get("rollover_reason") or "前日跌停顺延，次日开盘优先卖出")
                exec_hhmm = "0930"
                exec_time_bj = "09:25:00"
            elif stop_loss > 0 and open_p <= stop_loss:
                raw_sell_price = open_p
                trigger_source, base_reason = classify_stop_exit(str(pos.get("trailing_stage") or "initial"), is_gap_open=True)
                sell_reason = f"{base_reason}({open_p:.2f}<=触发线{stop_loss:.2f})"
                exec_hhmm = "0931"
                exec_time_bj = "09:31:00"
            elif take_profit > 0 and open_p >= take_profit:
                raw_sell_price = open_p
                trigger_source = "take_profit"
                sell_reason = f"高开越过止盈({open_p:.2f}>=止盈{take_profit:.2f})开盘止盈"
                exec_hhmm = "0931"
                exec_time_bj = "09:31:00"
            elif stop_loss > 0 and low_p <= stop_loss:
                raw_sell_price = stop_loss
                trigger_source, base_reason = classify_stop_exit(str(pos.get("trailing_stage") or "initial"), is_gap_open=False)
                sell_reason = f"{base_reason}(最低{low_p:.2f}<=触发线{stop_loss:.2f})"
                exec_hhmm = "1130"
                exec_time_bj = "11:30:00"
            elif take_profit > 0 and high_p >= take_profit:
                raw_sell_price = take_profit
                trigger_source = "take_profit"
                sell_reason = f"盘中最高{high_p:.2f}触及止盈价{take_profit:.2f}"
                exec_hhmm = "1130"
                exec_time_bj = "11:30:00"
            elif sell_order is not None:
                sell_slot = str(sell_order.get("source_slot") or "close_decision")
                if closed_limit_down:
                    pos["pending_sell_rollover"] = True
                    pos["rollover_reason"] = str(sell_order.get("reason") or f"{'11:35午盘' if sell_slot == 'midday' else '14:30尾盘'}卖出挂单因收盘封死跌停顺延")
                else:
                    raw_sell_price = float(sell_order["ref_price"])
                    trigger_source = sell_slot
                    sell_reason = str(sell_order.get("reason") or f"{'11:35午盘' if sell_slot == 'midday' else '14:30尾盘'}信号卖出")
                    exec_hhmm = "1301" if sell_slot == "midday" else "1432"
                    exec_time_bj = "13:01:00" if sell_slot == "midday" else "14:32:00"

            if raw_sell_price is not None:
                slipped = round_half_up(raw_sell_price * (1.0 - slip), 2)
                exec_price = slipped
                if limit_down > 0:
                    exec_price = max(exec_price, limit_down)
                if limit_up > 0:
                    exec_price = min(exec_price, limit_up)
                intraday_events.append(
                    (
                        exec_hhmm,
                        0,
                        (code, ord_id),
                        {
                            "kind": "SELL",
                            "code": code,
                            "order_id": ord_id,
                            "fill_index": 1,
                            "exec_hhmm": exec_hhmm,
                            "exec_time_bj": exec_time_bj,
                            "exec_price": exec_price,
                            "trigger_source": trigger_source,
                            "reason": sell_reason,
                            "pricing_basis": "daily_approx",
                            "path_ambiguous": bool(stop_loss > 0 and low_p <= stop_loss and take_profit > 0 and high_p >= take_profit),
                        },
                    )
                )

    # Step 2: Resolve candidate BUY events (strictly no retroactive close < ma5 cancellation!)
    for order in same_day_buys:
        code = str(order["code"])
        order_slot = str(order.get("source_slot") or "close_decision")
        ord_id = str(order.get("order_id") or f"{target_trade_date}:BUY:{code}:O01")
        bar = daily_bars_by_code.get(code)
        if bar is None or bool(bar.get("suspended")):
            voided_orders.append({"order_id": ord_id, "code": code, "order_status": "MISSING_QUOTE", "reason": "停牌或无当日日线"})
            continue

        close_p = float(bar["close"])
        low_p = float(bar.get("low") or close_p)
        prev_close = float(bar.get("prev_close") or order["ref_price"])
        limit_down, limit_up = calc_limit_prices(prev_close, code, is_st=False, trade_date=target_trade_date, st_change_date=st_change_date)
        max_buy_price = float(order.get("max_buy_price") or 0.0)
        m1_bars = bar.get("m1_bars")

        if is_m1_day_complete(m1_bars):
            eff_start = str(
                order.get("effective_start_ts")
                or ("13:00:00" if order_slot == "midday" else "14:32:00")
            )
            eff_end = str(
                order.get("exec_end_ts")
                or ("13:15:00" if order_slot == "midday" else "14:56:00")
            )
            fill_res = resolve_order_fill_from_m1(
                m1_bars,
                side="BUY",
                effective_start_ts=eff_start,
                exec_end_ts=eff_end,
                order_shares=0,
                max_buy_price=max_buy_price,
                limit_down=limit_down,
                limit_up=limit_up,
                slip=slip,
            )
            if fill_res["order_status"] != "FILLED":
                voided_orders.append(
                    {
                        "order_id": ord_id,
                        "code": code,
                        "order_status": fill_res["order_status"],
                        "reason": fill_res["reason"],
                    }
                )
                continue
            exec_hhmm = str(fill_res["exec_hhmm"])
            exec_time_bj = str(fill_res["exec_time_bj"])
            exec_price = float(fill_res["exec_price"])
            p_basis = str(fill_res["pricing_basis"])
        else:
            if limit_up > 0 and (code in zt_set) and (low_p >= limit_up - 1e-6 or float(order["ref_price"]) >= limit_up - 1e-6):
                voided_orders.append({"order_id": ord_id, "code": code, "order_status": "LIMIT_UP_LOCKED", "reason": "一字涨停或已封死涨停买不进"})
                continue
            raw_buy_price = float(order["ref_price"])
            exec_price = round_half_up(raw_buy_price * (1.0 + slip), 2)
            if limit_up > 0:
                exec_price = min(exec_price, limit_up)
            if limit_down > 0:
                exec_price = max(exec_price, limit_down)
            if max_buy_price > 0 and exec_price > max_buy_price + 1e-6:
                voided_orders.append(
                    {
                        "order_id": ord_id,
                        "code": code,
                        "order_status": "ABOVE_MAX_BUY",
                        "reason": f"含滑点买价{exec_price:.2f}超追高上限{max_buy_price:.2f}",
                    }
                )
                continue
            exec_hhmm = "1301" if order_slot == "midday" else "1432"
            exec_time_bj = "13:01:00" if order_slot == "midday" else "14:32:00"
            p_basis = "daily_approx"

        intraday_events.append(
            (
                exec_hhmm,
                1,
                (-float(order.get("score", 0.0)), code, ord_id),
                {
                    "kind": "BUY",
                    "code": code,
                    "order": order,
                    "order_id": ord_id,
                    "order_slot": order_slot,
                    "exec_hhmm": exec_hhmm,
                    "exec_time_bj": exec_time_bj,
                    "exec_price": exec_price,
                    "pricing_basis": p_basis,
                },
            )
        )

    # Step 3: Execute all intraday events strictly in chronological order (SELLs before BUYs at identical minute)
    intraday_events.sort(key=lambda x: (x[0], x[1], x[2]))
    sold_codes: set[str] = set()

    def _intraday_position_price(pos_obj: Mapping[str, Any], at_hhmm: str) -> float:
        p_code = str(pos_obj["code"])
        p_bar = daily_bars_by_code.get(p_code) or {}
        m1_px = bar_price_at_or_before(p_bar.get("m1_bars"), at_hhmm)
        if m1_px is not None and m1_px > 0:
            return m1_px
        return float(p_bar.get("open") or p_bar.get("prev_close") or pos_obj.get("last_close") or pos_obj["avg_cost"])

    for _, _, _, ev in intraday_events:
        if ev["kind"] == "SELL":
            code = ev["code"]
            if code in sold_codes or code not in pos_by_code:
                continue
            pos = pos_by_code[code]
            exec_price = float(ev["exec_price"])
            wshares = float(pos["weight_shares"])
            gross_w = wshares * exec_price
            fee_w = gross_w * sell_fee_rate
            proceeds_w = gross_w - fee_w
            realized_ret_pct = round(((exec_price * (1.0 - sell_fee_rate)) / max(float(pos["avg_cost"]), 1e-6) - 1.0) * 100.0, 2)
            state["cash_weight"] = round(float(state["cash_weight"]) + proceeds_w, 8)
            sold_codes.add(code)
            del pos_by_code[code]
            ord_id = str(ev["order_id"])
            rid = str(pos.get("round_id") or make_round_id(str(pos.get("buy_date") or target_trade_date), code, 1))
            trades_today.append(
                {
                    "trade_id": make_fill_trade_id(ord_id, int(ev.get("fill_index") or 1)),
                    "order_id": ord_id,
                    "round_id": rid,
                    "trade_date": target_trade_date,
                    "exec_time_bj": str(ev["exec_time_bj"]),
                    "known_at_bj": "20:30:00",
                    "side": "SELL",
                    "code": code,
                    "name": str(pos.get("name") or code),
                    "weight_shares": round(wshares, 8),
                    "slot_weight": round(proceeds_w, 4),
                    "exec_price": exec_price,
                    "fee_rate_pct": round(sell_fee_rate * 100.0, 4),
                    "fee_total": round(fee_w, 8),
                    "realized_return_pct": realized_ret_pct,
                    "order_status": "FILLED",
                    "pricing_basis": str(ev["pricing_basis"]),
                    "path_ambiguous": bool(ev.get("path_ambiguous", False)),
                    "strategy_rule_version": strategy_ver,
                    "trigger_source": str(ev["trigger_source"]),
                    "reason": str(ev["reason"]),
                    "legacy_status": "",
                }
            )
        else:
            code = ev["code"]
            order = ev["order"]
            ord_id = str(ev["order_id"])
            order_slot = str(ev["order_slot"])
            exec_hhmm = str(ev["exec_hhmm"])
            if len(pos_by_code) >= max_positions:
                voided_orders.append({"order_id": ord_id, "code": code, "order_status": "MAX_POSITIONS", "reason": "公开验证账已满仓"})
                continue
            if code in pos_by_code:
                voided_orders.append({"order_id": ord_id, "code": code, "order_status": "ALREADY_HELD", "reason": "已持有该股"})
                continue

            intraday_nav = float(state["cash_weight"]) + sum(
                float(p["weight_shares"]) * _intraday_position_price(p, exec_hhmm) for p in pos_by_code.values()
            )
            target_w = float(order.get("slot_weight") or default_slot_weight)
            alloc = min(intraday_nav * target_w, float(state["cash_weight"]))
            if alloc <= 1e-6:
                voided_orders.append({"order_id": ord_id, "code": code, "order_status": "INSUFFICIENT_FUNDS", "reason": "可用权重不足"})
                continue

            exec_price = float(ev["exec_price"])
            avg_cost = round(exec_price * (1.0 + buy_fee_rate), 6)
            wshares = round(alloc / avg_cost, 8)
            fee_w = round(wshares * exec_price * buy_fee_rate, 8)
            state["cash_weight"] = round(max(0.0, float(state["cash_weight"]) - alloc), 8)
            rid = make_round_id(target_trade_date, code, 1)
            init_sl = float(order.get("stop_loss") or round_half_up(exec_price * 0.95, 2))
            init_tp = float(order["take_profit"]) if order.get("take_profit") is not None else 0.0
            pos_by_code[code] = {
                "code": code,
                "name": str(order.get("name") or code),
                "board_code": str(order.get("board_code") or ""),
                "board_name": str(order.get("board_name") or ""),
                "round_id": rid,
                "weight_shares": wshares,
                "sellable": False,
                "avg_cost": avg_cost,
                "buy_date": target_trade_date,
                "last_close": exec_price,
                "peak_price": exec_price,
                "trailing_stage": "initial",
                "stop_loss": init_sl,
                "take_profit": init_tp,
                "abandon_rule": str(order.get("abandon_rule") or ""),
                "pending_sell_rollover": False,
                "rollover_reason": "",
            }
            trades_today.append(
                {
                    "trade_id": make_fill_trade_id(ord_id, 1),
                    "order_id": ord_id,
                    "round_id": rid,
                    "trade_date": target_trade_date,
                    "exec_time_bj": str(ev["exec_time_bj"]),
                    "known_at_bj": "20:30:00",
                    "side": "BUY",
                    "code": code,
                    "name": str(order.get("name") or code),
                    "weight_shares": wshares,
                    "slot_weight": round(target_w, 4),
                    "exec_price": exec_price,
                    "fee_rate_pct": round(buy_fee_rate * 100.0, 4),
                    "fee_total": fee_w,
                    "realized_return_pct": 0.0,
                    "order_status": "FILLED",
                    "pricing_basis": str(ev["pricing_basis"]),
                    "path_ambiguous": False,
                    "strategy_rule_version": strategy_ver,
                    "trigger_source": order_slot,
                    "reason": str(order.get("reason") or ("11:35午盘公开信号买入" if order_slot == "midday" else "14:30尾盘公开信号买入")),
                    "legacy_status": "",
                }
            )

    # Step 4: 15:00 EOD mark-to-market, trailing ratchet & next-day rollover for EOD MA10 break
    remaining_positions = list(pos_by_code.values())
    for pos in remaining_positions:
        code = str(pos["code"])
        bar = daily_bars_by_code.get(code)
        if bar is None or bool(bar.get("suspended")):
            continue
        high_p = float(bar.get("high") or bar["close"])
        close_p = float(bar["close"])
        pos["last_close"] = round_half_up(close_p, 2)
        if str(pos.get("buy_date", "")) < target_trade_date:
            eod_high_close_by_code[code] = (high_p, close_p)
            if pos.get("sellable") and ma10_exit_enabled and float(bar.get("ma10") or 0.0) > 0 and close_p < float(bar["ma10"]):
                ma10_v = float(bar["ma10"])
                pos["pending_sell_rollover"] = True
                pos["rollover_reason"] = f"收盘{close_p:.2f}跌破10日线{ma10_v:.2f}，次日开盘集合竞价卖出"
        else:
            init_peak = round_half_up(max(float(pos.get("peak_price") or close_p), close_p), 2)
            tr_new = update_trailing_stop(
                avg_cost=float(pos["avg_cost"]),
                peak_price=init_peak,
                current_stop_loss=float(pos.get("stop_loss") or 0.0),
                current_stage="initial",
                strategy_cfg=strategy_cfg,
            )
            pos["peak_price"] = init_peak
            pos["stop_loss"] = tr_new["stop_loss"]
            pos["trailing_stage"] = tr_new["trailing_stage"]

    state["positions"] = remaining_positions
    state["pending_orders"] = []

    # 2.5 Strictly causal EOD trailing stop ratchet for surviving positions held from BEFORE today
    for pos in state["positions"]:
        if str(pos.get("buy_date", "")) < target_trade_date and str(pos["code"]) in eod_high_close_by_code:
            hi_p, cl_p = eod_high_close_by_code[str(pos["code"])]
            pos["peak_price"] = round_half_up(
                max(float(pos.get("peak_price") or pos["avg_cost"]), hi_p, cl_p),
                2,
            )
            tr = update_trailing_stop(
                avg_cost=float(pos["avg_cost"]),
                peak_price=float(pos["peak_price"]),
                current_stop_loss=float(pos.get("stop_loss") or 0.0),
                current_stage=str(pos.get("trailing_stage") or "initial"),
                strategy_cfg=strategy_cfg,
            )
            pos["stop_loss"] = tr["stop_loss"]
            pos["trailing_stage"] = tr["trailing_stage"]

    # 3. Recompute unit_nav, 15% drawdown pause, 10-day cooldown auto-restart, and all 5 benchmark NAVs/excess returns
    market_w = round(sum(float(p["weight_shares"]) * float(p["last_close"]) for p in state["positions"]), 8)
    cash_w = round(float(state["cash_weight"]), 8)
    unit_nav = round(cash_w + market_w, 6)
    peak_nav = max(float(state.get("peak_unit_nav") or 1.0), unit_nav)
    dd_pct = round(max(0.0, (peak_nav - unit_nav) / peak_nav), 6) if peak_nav > 0 else 0.0
    all_time_peak = max(float(state.get("all_time_peak_unit_nav") or 0.0), peak_nav, unit_nav)
    global_dd = round(max(0.0, (all_time_peak - unit_nav) / all_time_peak), 6) if all_time_peak > 0 else 0.0

    state["cash_weight"] = cash_w
    state["unit_nav"] = unit_nav
    state["peak_unit_nav"] = peak_nav
    state["all_time_peak_unit_nav"] = round(all_time_peak, 6)
    state["current_drawdown_pct"] = dd_pct
    state["global_drawdown_pct"] = global_dd

    regime_str = str((market_regime or {}).get("regime") or "")
    if not was_paused_before_eod:
        if dd_pct > max_dd_pct:
            state["buy_paused"] = True
            state["pause_trading_days"] = 0
            state["pause_events_count"] = int(state.get("pause_events_count") or 0) + 1
            state["pause_reason"] = f"公开验证净值回撤{dd_pct*100:.2f}%超过15%红线，进入{cooldown_days}交易日冷静期"
            tid = _next_audit_trade_id(existing_trades + trades_today, target_trade_date, "RISK_PAUSE")
            trades_today.append(
                {
                    "trade_id": tid,
                    "trade_date": target_trade_date,
                    "side": "RISK_PAUSE",
                    "code": "RISK",
                    "name": "回撤熔断",
                    "slot_weight": 0.0,
                    "exec_price": round(unit_nav, 4),
                    "fee_rate_pct": 0.0,
                    "realized_return_pct": 0.0,
                    "trigger_source": "risk_pause",
                    "reason": state["pause_reason"],
                }
            )
    else:
        state["pause_trading_days"] = int(state.get("pause_trading_days") or 0) + 1
        regime_ok = (not resume_req_attack) or (regime_str == "attack")
        sent_ok = (sentiment_score is not None) and (float(sentiment_score) >= resume_min_sent)
        if state["pause_trading_days"] >= cooldown_days and regime_ok and sent_ok:
            state["buy_paused"] = False
            state["pause_trading_days"] = 0
            state["pause_reason"] = ""
            state["peak_unit_nav"] = unit_nav
            state["current_drawdown_pct"] = 0.0
            state["unlocked_at"] = target_trade_date
            state["resume_events_count"] = int(state.get("resume_events_count") or 0) + 1
            peak_nav = unit_nav
            dd_pct = 0.0
            tid = _next_audit_trade_id(existing_trades + trades_today, target_trade_date, "RISK_RESUME")
            trades_today.append(
                {
                    "trade_id": tid,
                    "trade_date": target_trade_date,
                    "side": "RISK_RESUME",
                    "code": "RISK",
                    "name": "冷静期重启",
                    "slot_weight": 0.0,
                    "exec_price": round(unit_nav, 4),
                    "fee_rate_pct": 0.0,
                    "realized_return_pct": 0.0,
                    "trigger_source": "risk_resume",
                    "reason": f"冷静满{cooldown_days}交易日且大盘回归进攻期，自动重启开仓",
                }
            )

    bases = state.setdefault("benchmark_base_closes", {})
    prev_map = benchmark_prev_closes or {}
    benchmarks: dict[str, dict[str, float]] = {}
    exposure_pct = round((market_w / unit_nav) * 100.0, 2) if unit_nav > 0 else 0.0
    nav_row: dict[str, Any] = {
        "trade_date": target_trade_date,
        "cash_weight": round(cash_w, 4),
        "ledger_cash_weight": round(cash_w, 4),
        "frozen_cash_weight": 0.0,
        "available_cash_weight": round(cash_w, 4),
        "market_weight": round(market_w, 4),
        "exposure_pct": exposure_pct,
        "unit_nav": round(unit_nav, 4),
        "peak_unit_nav": round(peak_nav, 4),
        "drawdown_pct": round(dd_pct * 100.0, 2),
        "cycle_drawdown_pct": round(dd_pct * 100.0, 2),
        "global_drawdown_pct": round(global_dd * 100.0, 2),
        "positions_count": len(state["positions"]),
        "buy_paused": state["buy_paused"],
        "strategy_rule_version": strategy_ver,
    }
    for bcode in PUBLIC_BENCHMARK_CODES:
        bclose = float(benchmark_closes.get(bcode) or 0.0)
        if bcode not in bases and bclose > 0:
            anchor = float(prev_map.get(bcode) or bclose)
            if anchor > 0:
                bases[bcode] = round_half_up(anchor, 4)
        bbase = float(bases.get(bcode) or 0.0)
        bnav = round(bclose / bbase, 4) if (bclose > 0 and bbase > 0) else 1.0
        ex_pct = round((unit_nav - bnav) * 100.0, 2)
        benchmarks[bcode] = {"nav": bnav, "excess_return_pct": ex_pct}
        nav_row[f"nav_{bcode}"] = bnav
        nav_row[f"excess_{bcode}"] = ex_pct

    state["as_of_date"] = target_trade_date
    state["last_slot"] = "afterhours"
    state["last_run_id"] = f"{target_trade_date}:afterhours"

    if track_dir is not None:
        save_public_track_state(state, track_dir)
        if trades_today:
            upsert_public_track_trades(trades_today, track_dir)
        upsert_public_track_nav(nav_row, track_dir)

    return {
        "skipped_idempotent": False,
        "trades_today": trades_today,
        "voided_orders": voided_orders,
        "suspended_codes": suspended_codes,
        "benchmarks": benchmarks,
        "nav_row": nav_row,
        "state": state,
    }


def unlock_public_track_drawdown(
    state: dict[str, Any],
    *,
    reason: str,
    as_of_date: str,
    track_dir: Path | None = None,
) -> dict[str, Any]:
    """Maintainer unlock for public_track 15% drawdown pause; logs audit entry and resets peak_unit_nav."""
    clean_reason = str(reason or "").strip()
    if not clean_reason:
        raise PaperAccountError("解除公开验证账熔断必须填写复盘说明 (--unlock-reason)。")

    cur_nav = float(state.get("unit_nav") or 1.0)
    _ensure_account_risk_fields(state)
    state["buy_paused"] = False
    state["pause_reason"] = ""
    state["pause_trading_days"] = 0
    state["unlocked_at"] = now_beijing().strftime("%Y-%m-%d %H:%M:%S+08:00")
    state["peak_unit_nav"] = cur_nav
    state["current_drawdown_pct"] = 0.0
    state["as_of_date"] = as_of_date
    state["last_slot"] = "unlock_public_track"
    state["last_run_id"] = f"{as_of_date}:unlock_public_track"

    existing = load_public_track_trades(track_dir) if track_dir is not None else []
    tid = _next_audit_trade_id(existing, as_of_date, "SYNC_AUDIT")
    audit = {
        "trade_id": tid,
        "trade_date": as_of_date,
        "side": "SYNC_AUDIT",
        "code": "RISK",
        "name": "公开账本解除熔断",
        "slot_weight": 0.0,
        "exec_price": round(cur_nav, 4),
        "fee_rate_pct": 0.0,
        "realized_return_pct": 0.0,
        "trigger_source": "maintainer_unlock",
        "reason": f"维护者复盘解锁(水位重置为{cur_nav:.4f}): {clean_reason}",
    }
    if track_dir is not None:
        save_public_track_state(state, track_dir)
        upsert_public_track_trades([audit], track_dir)
    return audit
