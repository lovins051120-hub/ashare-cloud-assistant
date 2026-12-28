"""Comprehensive offline unit tests for Phase 3 paper account, corporate actions, suspension, EOD matching, and CLI."""

from __future__ import annotations

from pathlib import Path

import pytest

from ashare.account.paper import (
    PaperAccountError,
    apply_deposit,
    apply_remove_position,
    apply_set_position,
    apply_t_plus_one_unlock,
    apply_unlock_drawdown,
    apply_withdraw,
    init_account_state,
    load_account_state,
    load_nav_csv,
    load_or_init_account,
    load_trades_csv,
    save_account_state,
    set_pending_orders,
    settle_afterhours,
)
from ashare.config import AccountConfigError, load_account_config, load_settings


def test_load_or_init_ssot_and_t_plus_one_unlock(tmp_path: Path) -> None:
    cfg = load_account_config()

    # No state.json and no capital -> AccountConfigError (no hardcoded 6400)
    with pytest.raises(AccountConfigError):
        load_or_init_account(tmp_path, cfg, env={})

    # Initialize via CLI capital
    state, created = load_or_init_account(tmp_path, cfg, as_of_date="2026-12-24", cli_capital=15000.0)
    assert created is True
    assert state["initial_capital"] == 15000.0
    assert state["benchmark_base_closes"] == {}

    # Add a position bought on 2026-12-24 with sellable_shares=0
    state["positions"].append(
        {
            "code": "600100",
            "name": "龙头A",
            "board_code": "BK1",
            "board_name": "半导体",
            "shares": 400,
            "sellable_shares": 0,
            "avg_cost": 10.02,
            "buy_date": "2026-12-24",
            "last_close": 10.00,
            "stop_loss": 9.50,
            "take_profit": 10.80,
            "abandon_rule": "",
            "pending_sell_rollover": False,
            "rollover_reason": "",
        }
    )
    # Same-day: stays locked (T+1)
    apply_t_plus_one_unlock(state, "2026-12-24")
    assert state["positions"][0]["sellable_shares"] == 0
    # Next trading day: automatically unlocked upon loading
    apply_t_plus_one_unlock(state, "2026-12-25")
    assert state["positions"][0]["sellable_shares"] == 400


def test_corporate_actions_cash_dividend_and_10_for_10_split_no_false_stop_or_pause(tmp_path: Path) -> None:
    cfg = load_account_config()
    settings = load_settings()

    # Case A: 4% cash dividend (10派4.0元 -> 0.40/share). Stock closes 10.00 -> ex-div prev_close=9.60.
    # Without corporate-action adjustment, open=9.60 <= stop_loss=9.70 would trigger false stop-loss!
    state = init_account_state(10000.0, as_of_date="2026-12-24")
    state["cash"] = 6000.0
    state["positions"].append(
        {
            "code": "600100",
            "name": "红利股",
            "board_code": "BK1",
            "board_name": "电力",
            "shares": 400,
            "sellable_shares": 400,
            "avg_cost": 10.00,
            "buy_date": "2026-12-20",
            "last_close": 10.00,
            "stop_loss": 9.70,
            "take_profit": 10.80,
            "abandon_rule": "",
            "pending_sell_rollover": False,
            "rollover_reason": "",
        }
    )
    res_div = settle_afterhours(
        state,
        target_trade_date="2026-12-25",
        daily_bars_by_code={
            "600100": {"open": 9.60, "high": 9.72, "low": 9.55, "close": 9.65, "prev_close": 9.60, "volume_lots": 10000, "amount_yuan": 1e8}
        },
        benchmark_closes={"000001": 3500.0},
        benchmark_prev_closes={"000001": 3500.0},
        account_cfg=cfg,
        settings_cfg=settings,
        dividend_events_by_code={
            "600100": [{"ex_dividend_date": "2026-12-25", "cash_div_per_share": 0.40, "stock_div_per_share": 0.0, "plan_profile": "10派4元"}]
        },
        account_dir=tmp_path / "div_case",
    )
    # Position MUST still be held (adjusted stop_loss = 9.70 * 0.96 = 9.31 < low 9.55!), cash credited +160 RMB
    assert len(state["positions"]) == 1
    assert state["positions"][0]["stop_loss"] == 9.31
    assert state["cash"] == 6160.0
    assert state["buy_paused"] is False
    assert state["unit_nav"] > 1.0  # 6160 + 400*9.65 = 10020 -> nav=1.002
    assert any(t["side"] == "DIVIDEND" for t in res_div["trades_today"])

    # Case B: 10送10 stock split (20.00 -> prev_close=10.00). Must double shares & halve stops with ZERO false drawdown!
    state2 = init_account_state(10000.0, as_of_date="2026-12-24")
    state2["cash"] = 2000.0
    state2["positions"].append(
        {
            "code": "600200",
            "name": "高送转股",
            "board_code": "BK2",
            "board_name": "科技",
            "shares": 400,
            "sellable_shares": 400,
            "avg_cost": 20.00,
            "buy_date": "2026-12-20",
            "last_close": 20.00,
            "stop_loss": 19.00,
            "take_profit": 21.60,
            "abandon_rule": "",
            "pending_sell_rollover": False,
            "rollover_reason": "",
        }
    )
    settle_afterhours(
        state2,
        target_trade_date="2026-12-25",
        daily_bars_by_code={
            "600200": {"open": 10.05, "high": 10.20, "low": 9.95, "close": 10.10, "prev_close": 10.00, "volume_lots": 20000, "amount_yuan": 2e8}
        },
        benchmark_closes={"000001": 3500.0},
        benchmark_prev_closes={"000001": 3500.0},
        account_cfg=cfg,
        settings_cfg=settings,
        dividend_events_by_code={
            "600200": [{"ex_dividend_date": "2026-12-25", "cash_div_per_share": 0.0, "stock_div_per_share": 1.0, "plan_profile": "10转10股"}]
        },
        account_dir=tmp_path / "split_case",
    )
    assert len(state2["positions"]) == 1
    assert state2["positions"][0]["shares"] == 800
    assert state2["positions"][0]["stop_loss"] == 9.50
    assert state2["positions"][0]["take_profit"] == 10.80
    assert state2["buy_paused"] is False
    assert state2["unit_nav"] == pytest.approx(1.008, abs=1e-4)  # 2000 + 800*10.10 = 10080


def test_suspended_holding_does_not_fail_and_preserves_last_close(tmp_path: Path) -> None:
    cfg = load_account_config()
    settings = load_settings()
    state = init_account_state(10000.0, as_of_date="2026-12-24")
    state["cash"] = 5000.0
    state["positions"].append(
        {
            "code": "600300",
            "name": "停牌股",
            "board_code": "BK1",
            "board_name": "半导体",
            "shares": 500,
            "sellable_shares": 500,
            "avg_cost": 10.00,
            "buy_date": "2026-12-20",
            "last_close": 10.50,
            "stop_loss": 9.50,
            "take_profit": 10.80,
            "abandon_rule": "",
            "pending_sell_rollover": False,
            "rollover_reason": "",
        }
    )
    res = settle_afterhours(
        state,
        target_trade_date="2026-12-25",
        daily_bars_by_code={"600300": None},  # Suspended: no bar on target_trade_date
        benchmark_closes={"000001": 3500.0},
        benchmark_prev_closes={"000001": 3500.0},
        account_cfg=cfg,
        settings_cfg=settings,
        account_dir=tmp_path,
    )
    assert res["suspended_codes"] == ["600300"]
    assert len(state["positions"]) == 1
    assert state["positions"][0]["last_close"] == 10.50
    assert res["nav_row"]["total_equity"] == 10250.0  # 5000 + 500*10.50


def test_eod_matching_stop_priority_limit_down_clamp_rollover_and_buy_rules(tmp_path: Path) -> None:
    cfg = load_account_config()
    settings = load_settings()

    # 1. Both stop_loss & take_profit touched intraday -> conservative STOP-LOSS wins; also verify no slippage double-deduction
    state = init_account_state(10000.0, as_of_date="2026-12-24")
    state["cash"] = 5000.0
    state["positions"].append(
        {
            "code": "600100",
            "name": "双触股",
            "board_code": "BK1",
            "board_name": "半导体",
            "shares": 500,
            "sellable_shares": 500,
            "avg_cost": 10.02,
            "buy_date": "2026-12-20",
            "last_close": 10.00,
            "stop_loss": 9.50,
            "take_profit": 10.80,
            "abandon_rule": "",
            "pending_sell_rollover": False,
            "rollover_reason": "",
        }
    )
    # Also test 14:30 BUY order voided on exceeding max_buy_price AND another BUY filled after SELL frees cash!
    set_pending_orders(
        state,
        [
            {"order_id": "2026-12-25:BUY:600200", "trade_date": "2026-12-25", "side": "BUY", "code": "600200", "name": "超上限股", "board_code": "BK2", "board_name": "稀土", "score": 90.0, "ma5": 10.00, "shares": 400, "ref_price": 10.30, "max_buy_price": 10.25, "stop_loss": 9.60, "take_profit": 10.91, "abandon_rule": "", "reason": "测试"},
            {"order_id": "2026-12-25:BUY:600201", "trade_date": "2026-12-25", "side": "BUY", "code": "600201", "name": "合规买股", "board_code": "BK3", "board_name": "电力", "score": 80.0, "ma5": 10.00, "shares": 400, "ref_price": 10.10, "max_buy_price": 10.25, "stop_loss": 9.60, "take_profit": 10.91, "abandon_rule": "", "reason": "测试"},
        ],
        target_trade_date="2026-12-25",
    )
    res = settle_afterhours(
        state,
        target_trade_date="2026-12-25",
        daily_bars_by_code={
            "600100": {"open": 10.00, "high": 10.90, "low": 9.40, "close": 10.20, "prev_close": 10.00, "volume_lots": 50000, "amount_yuan": 5e8},
            "600200": {"open": 10.10, "high": 10.35, "low": 9.85, "close": 10.30, "prev_close": 10.00, "volume_lots": 50000, "amount_yuan": 5e8},
            "600201": {"open": 10.00, "high": 10.20, "low": 9.95, "close": 10.15, "prev_close": 10.00, "volume_lots": 50000, "amount_yuan": 5e8},
        },
        benchmark_closes={"000001": 3500.0},
        benchmark_prev_closes={"000001": 3500.0},
        account_cfg=cfg,
        settings_cfg=settings,
        account_dir=tmp_path / "case1",
    )
    sell_tr = next(t for t in res["trades_today"] if t["side"] == "SELL")
    buy_tr = next(t for t in res["trades_today"] if t["side"] == "BUY")
    assert sell_tr["trigger_source"] == "stop_loss"
    assert sell_tr["exec_price"] == 9.49  # round_half_up(9.50 * 0.999, 2)
    # Verify slippage_cost is NOT double-deducted from net_amount
    assert sell_tr["net_amount"] == pytest.approx(
        sell_tr["gross_amount"] - sell_tr["commission"] - sell_tr["transfer_fee"] - sell_tr["stamp_duty"],
        abs=1e-6,
    )
    assert buy_tr["code"] == "600201"
    assert buy_tr["net_amount"] == pytest.approx(
        buy_tr["gross_amount"] + buy_tr["commission"] + buy_tr["transfer_fee"],
        abs=1e-6,
    )
    assert any(v["code"] == "600200" and "追高上限" in v["reason"] for v in res["voided_orders"])

    # Same-day idempotent rerun must NOT duplicate trades or mutate cash
    cash_after = state["cash"]
    res_dup = settle_afterhours(
        state,
        target_trade_date="2026-12-25",
        daily_bars_by_code={},
        account_cfg=cfg,
        settings_cfg=settings,
        account_dir=tmp_path / "case1",
    )
    assert res_dup["skipped_idempotent"] is True
    assert state["cash"] == cash_after
    assert len(load_trades_csv(tmp_path / "case1")) == 2

    # 2. 14:30 SELL sealed at limit-down persists rollover even after pending_orders cleared, then sells on Day 3 after Day 2 one-word limit-down
    st_ro = init_account_state(10000.0, as_of_date="2026-12-22")
    st_ro["cash"] = 5000.0
    st_ro["positions"].append(
        {
            "code": "600400",
            "name": "跌停股",
            "board_code": "BK9",
            "board_name": "退潮板",
            "shares": 500,
            "sellable_shares": 500,
            "avg_cost": 10.00,
            "buy_date": "2026-12-20",
            "last_close": 10.00,
            "stop_loss": 8.00,  # Far below so only 14:30 SELL triggers
            "take_profit": 12.00,
            "abandon_rule": "",
            "pending_sell_rollover": False,
            "rollover_reason": "",
        }
    )
    set_pending_orders(
        st_ro,
        [{"order_id": "2026-12-23:SELL:600400", "trade_date": "2026-12-23", "side": "SELL", "code": "600400", "name": "跌停股", "ref_price": 9.10, "shares": 500, "reason": "所属板块转退潮"}],
        target_trade_date="2026-12-23",
    )
    # Day 1 (12-23): closes sealed at limit-down 9.00 -> rollover persisted, pending_orders cleared
    settle_afterhours(
        st_ro,
        target_trade_date="2026-12-23",
        daily_bars_by_code={"600400": {"open": 9.50, "high": 9.60, "low": 9.00, "close": 9.00, "prev_close": 10.00, "volume_lots": 10000, "amount_yuan": 9e7}},
        benchmark_closes={"000001": 3500.0},
        benchmark_prev_closes={"000001": 3500.0},
        account_cfg=cfg,
        settings_cfg=settings,
    )
    assert st_ro["pending_orders"] == []
    assert st_ro["positions"][0]["pending_sell_rollover"] is True

    # Day 2 (12-24): all-day one-word limit-down (high == low == 8.10) -> STILL cannot sell, stays rolled over
    settle_afterhours(
        st_ro,
        target_trade_date="2026-12-24",
        daily_bars_by_code={"600400": {"open": 8.10, "high": 8.10, "low": 8.10, "close": 8.10, "prev_close": 9.00, "volume_lots": 500, "amount_yuan": 4e6}},
        benchmark_closes={"000001": 3500.0},
        account_cfg=cfg,
        settings_cfg=settings,
    )
    assert len(st_ro["positions"]) == 1
    assert st_ro["positions"][0]["pending_sell_rollover"] is True

    # Day 3 (12-25): opens at limit-down 7.29 then bounces (high=7.60 > 7.29) -> sells at open clamped >= limit_down (7.29)!
    res_d3 = settle_afterhours(
        st_ro,
        target_trade_date="2026-12-25",
        daily_bars_by_code={"600400": {"open": 7.29, "high": 7.60, "low": 7.29, "close": 7.50, "prev_close": 8.10, "volume_lots": 30000, "amount_yuan": 2e8}},
        benchmark_closes={"000001": 3500.0},
        account_cfg=cfg,
        settings_cfg=settings,
    )
    assert len(st_ro["positions"]) == 0
    assert res_d3["trades_today"][0]["trigger_source"] == "rollover_sell"
    assert res_d3["trades_today"][0]["exec_price"] == 7.29  # Clamped at limit_down, NOT 7.28!


def test_drawdown_pause_unlock_unitized_deposit_withdraw_and_manual_ops(tmp_path: Path) -> None:
    cfg = load_account_config()
    settings = load_settings()
    acct_dir = tmp_path / "acct"

    # 1. Init with custom capital 20000
    st = init_account_state(20000.0, as_of_date="2026-12-22")
    save_account_state(st, acct_dir)
    st = load_account_state(acct_dir)
    assert st is not None and st["initial_capital"] == 20000.0

    # 2. Manual set-position (omitted stop_loss/take_profit/board_code -> defaults -5%/+8%, empty board_code)
    apply_set_position(
        st,
        code="600500",
        shares=1000,
        cost=15.00,
        buy_date="2026-12-22",
        as_of_date="2026-12-22",
        adjust_cash=True,
        account_dir=acct_dir,
    )
    st = load_account_state(acct_dir)
    assert st["cash"] == 5000.0
    assert st["positions"][0]["stop_loss"] == 14.25
    assert st["positions"][0]["take_profit"] == 0.0
    assert st["positions"][0]["peak_price"] == 15.0
    assert st["positions"][0]["trailing_stage"] == "initial"
    assert st["positions"][0]["board_code"] == ""

    # 3. Simulate big drop causing >15% drawdown (15.00 -> 11.00, equity=16000, nav=0.80, dd=20% > 15%)
    st["positions"][0]["stop_loss"] = 10.00  # Avoid stop-loss selling so we test EOD drawdown pause
    settle_afterhours(
        st,
        target_trade_date="2026-12-23",
        daily_bars_by_code={"600500": {"open": 13.5, "high": 13.5, "low": 11.0, "close": 11.0, "prev_close": 15.0, "volume_lots": 50000, "amount_yuan": 5e8}},
        benchmark_closes={"000001": 3500.0},
        benchmark_prev_closes={"000001": 3500.0},
        account_cfg=cfg,
        settings_cfg=settings,
        account_dir=acct_dir,
    )
    assert st["buy_paused"] is True
    assert st["unit_nav"] == pytest.approx(0.80, abs=1e-4)

    # 4. Unitized deposit & withdraw MUST preserve exact unit_nav == 0.80!
    nav_before = st["unit_nav"]
    apply_deposit(st, amount=4000.0, as_of_date="2026-12-24", account_dir=acct_dir)
    assert st["unit_nav"] == pytest.approx(nav_before, abs=1e-5)
    assert st["cash"] == 9000.0

    apply_withdraw(st, amount=2000.0, as_of_date="2026-12-24", account_dir=acct_dir)
    assert st["unit_nav"] == pytest.approx(nav_before, abs=1e-5)
    assert st["cash"] == 7000.0

    with pytest.raises(PaperAccountError):
        apply_withdraw(st, amount=99999.0, as_of_date="2026-12-24")

    # 5. Manual unlock-drawdown resets buy_paused=False & peak_unit_nav = current unit_nav
    apply_unlock_drawdown(st, reason="复盘完成，市场企稳恢复", as_of_date="2026-12-24", account_dir=acct_dir)
    st = load_account_state(acct_dir)
    assert st["buy_paused"] is False
    assert st["peak_unit_nav"] == pytest.approx(st["unit_nav"], abs=1e-5)
    assert st["current_drawdown_pct"] == 0.0

    # 6. Manual remove-position closes holding with real sell-side fees
    apply_remove_position(st, code="600500", sell_price=12.00, as_of_date="2026-12-25", account_cfg=cfg, account_dir=acct_dir)
    st = load_account_state(acct_dir)
    assert st["positions"] == []
    trades = load_trades_csv(acct_dir)
    manual_sell = next(t for t in trades if t["side"] == "SELL" and t["trigger_source"] == "manual_sync")
    assert float(manual_sell["stamp_duty"]) == 6.0  # 12000 * 0.0005
    assert len(load_nav_csv(acct_dir)) == 1


def test_buy_void_limit_up_chase_cap_stepdown_and_dividend_fallback() -> None:
    cfg = load_account_config()
    settings = load_settings()

    # 1. One-word limit-up -> voided; BUY > max_buy_price -> voided; BUY slight cash shortfall -> steps down 100 shares
    st = init_account_state(6000.0, as_of_date="2026-12-24")
    set_pending_orders(
        st,
        [
            {"order_id": "2026-12-25:BUY:600601", "trade_date": "2026-12-25", "side": "BUY", "code": "600601", "name": "一字封板股", "board_code": "BK1", "board_name": "半导体", "score": 95.0, "ma5": 10.0, "shares": 400, "ref_price": 11.00, "max_buy_price": 11.00, "stop_loss": 9.98, "take_profit": 11.34, "abandon_rule": "", "reason": "测试"},
            {"order_id": "2026-12-25:BUY:600602", "trade_date": "2026-12-25", "side": "BUY", "code": "600602", "name": "超上限股", "board_code": "BK2", "board_name": "稀土", "score": 90.0, "ma5": 10.0, "shares": 400, "ref_price": 10.70, "max_buy_price": 10.66, "stop_loss": 9.98, "take_profit": 11.34, "abandon_rule": "", "reason": "测试"},
            {"order_id": "2026-12-25:BUY:600603", "trade_date": "2026-12-25", "side": "BUY", "code": "600603", "name": "微差降手股", "board_code": "BK3", "board_name": "电力", "score": 85.0, "ma5": 10.0, "shares": 600, "ref_price": 10.00, "max_buy_price": 10.15, "stop_loss": 9.50, "take_profit": 10.80, "abandon_rule": "", "reason": "测试"},
        ],
        target_trade_date="2026-12-25",
    )
    res = settle_afterhours(
        st,
        target_trade_date="2026-12-25",
        daily_bars_by_code={
            "600601": {"open": 11.0, "high": 11.0, "low": 11.0, "close": 11.00, "prev_close": 10.00, "volume_lots": 50000, "amount_yuan": 5e8},
            "600602": {"open": 10.2, "high": 10.8, "low": 10.1, "close": 10.75, "prev_close": 10.00, "volume_lots": 50000, "amount_yuan": 5e8},
            "600603": {"open": 10.0, "high": 10.1, "low": 9.95, "close": 10.05, "prev_close": 10.00, "volume_lots": 50000, "amount_yuan": 5e8},
        },
        zt_codes=["600601"],
        benchmark_closes={"000001": 3500.0},
        benchmark_prev_closes={"000001": 3500.0},
        account_cfg=cfg,
        settings_cfg=settings,
    )
    void_map = {v["code"]: v["reason"] for v in res["voided_orders"]}
    assert "涨停" in void_map["600601"]
    assert "超过追高上限" in void_map["600602"]
    # 600603 wanted 600 shares @ 10.01 = 6006 + fee > 6000 -> auto stepped down to 500 shares = 5005 + fee <= 6000!
    assert len(st["positions"]) == 1
    assert st["positions"][0]["code"] == "600603"
    assert st["positions"][0]["shares"] == 500

    # 2. Corporate action fallback when dividend API unavailable preserves unit_nav continuity
    st2 = init_account_state(10000.0, as_of_date="2026-12-24")
    apply_set_position(
        st2,
        code="600700",
        shares=500,
        cost=10.00,
        buy_date="2026-12-20",
        as_of_date="2026-12-24",
        adjust_cash=False,  # Re-anchor units -> unit_nav MUST remain 1.0
    )
    assert st2["unit_nav"] == pytest.approx(1.0, abs=1e-6)
    settle_afterhours(
        st2,
        target_trade_date="2026-12-25",
        daily_bars_by_code={"600700": {"open": 9.40, "high": 9.50, "low": 9.35, "close": 9.40, "prev_close": 9.40, "volume_lots": 20000, "amount_yuan": 2e8}},
        benchmark_closes={"000001": 3500.0},
        benchmark_prev_closes={"000001": 3500.0},
        account_cfg=cfg,
        settings_cfg=settings,
        dividend_fetcher=lambda _: (_ for _ in ()).throw(RuntimeError("api down")),
    )
    # 6% ex-div gap handled cleanly by fallback -> NOT stopped out, unit_nav stays 1.0000!
    assert len(st2["positions"]) == 1
    assert st2["unit_nav"] == pytest.approx(1.0, abs=1e-5)


def test_public_verification_track_unit_nav_5_benchmarks_and_unlock(tmp_path: Path) -> None:
    from ashare.account.paper import (
        init_public_track_state,
        load_public_track_nav,
        load_public_track_trades,
        select_public_track_orders,
        set_public_pending_orders,
        settle_public_verification_track,
        unlock_public_track_drawdown,
    )

    cfg = load_account_config()
    settings = load_settings()
    track_dir = tmp_path / "public_track"

    # 1. Capital-agnostic state: NO initial_capital RMB field, starts at unit_nav=1.0, cash_weight=1.0
    st = init_public_track_state(as_of_date="2026-12-23")
    assert "initial_capital" not in st
    assert st["unit_nav"] == 1.0
    assert st["cash_weight"] == 1.0

    # 2. Top-5 cap: candidates #1-#5 all blocked by same board BK1 except #1, while #6 is on BK2 with score 85.
    #    Strict Top-5 cap MUST pick ONLY #1 (slot_weight=0.50), NEVER reaching down to #6!
    cands = []
    for i in range(6):
        cands.append(
            {
                "code": f"600{101 + i}",
                "name": f"标的{i + 1}",
                "board_code": "BK1" if i < 5 else "BK2",
                "board_name": "半导体" if i < 5 else "电力",
                "board_stage": "走强",
                "score": 90.0 - i,
                "ma5": 9.80,
                "ref_price": 10.00,
                "prev_close": 9.80,
                "headroom_to_limit": 0.08,
                "max_buy_price": 10.15,
                "stop_loss": 9.50,
                "take_profit": 10.80,
                "abandon_rule": "破5日线放弃",
                "reason": "走强板块前排",
                "qualifies_public_rules": True,
                "rule_block_reasons": [],
            }
        )
    sel = select_public_track_orders(
        state=st,
        target_trade_date="2026-12-24",
        now_time_bj="14:30:00",
        sentiment={"score": 68.0},
        public_candidates=cands,
        board_lookup={},
        live_position_quotes={},
        account_cfg=cfg,
        settings_cfg=settings,
    )
    assert len(sel["buy_signals"]) == 1
    assert sel["buy_signals"][0]["code"] == "600101"
    assert sel["buy_signals"][0]["slot_weight"] == 0.50

    set_public_pending_orders(st, sel["buy_signals"], target_trade_date="2026-12-24")

    # 3. EOD settle Day 1 (12-24): buys 600101 at 10.01 (0.1% slip) + 0.051% proportional fee, anchors all 5 benchmarks
    res1 = settle_public_verification_track(
        st,
        target_trade_date="2026-12-24",
        daily_bars_by_code={
            "600101": {"open": 9.95, "high": 10.12, "low": 9.90, "close": 10.05, "prev_close": 9.80, "volume_lots": 50000, "amount_yuan": 5e8}
        },
        zt_codes=[],
        benchmark_closes={"000001": 3400.0, "000300": 4000.0, "399001": 11000.0, "399006": 2200.0, "000688": 1000.0},
        benchmark_prev_closes={"000001": 3380.0, "000300": 3990.0, "399001": 10900.0, "399006": 2180.0, "000688": 990.0},
        account_cfg=cfg,
        settings_cfg=settings,
        track_dir=track_dir,
    )
    assert len(st["positions"]) == 1
    assert st["positions"][0]["sellable"] is False  # T+1 locked
    assert set(res1["benchmarks"].keys()) == {"000001", "000300", "399001", "399006", "000688"}
    assert len(load_public_track_nav(track_dir)) == 1
    assert len(load_public_track_trades(track_dir)) == 1

    # 4. Day 2 (12-25): 10-for-10 split + 0.50 RMB cash div -> unit_nav MUST remain continuous (no false stop/pause)
    nav_before_div = st["unit_nav"]
    res2 = settle_public_verification_track(
        st,
        target_trade_date="2026-12-25",
        daily_bars_by_code={
            "600101": {"open": 4.78, "high": 4.82, "low": 4.75, "close": 4.775, "prev_close": 4.775, "volume_lots": 80000, "amount_yuan": 4e8}
        },
        zt_codes=[],
        benchmark_closes={"000001": 3410.0, "000300": 4010.0, "399001": 11050.0, "399006": 2210.0, "000688": 1005.0},
        benchmark_prev_closes={"000001": 3400.0, "000300": 4000.0, "399001": 11000.0, "399006": 2200.0, "000688": 1000.0},
        account_cfg=cfg,
        settings_cfg=settings,
        dividend_events_by_code={
            "600101": [{"code": "600101", "ex_dividend_date": "2026-12-25", "cash_div_per_share": 0.50, "stock_div_per_share": 1.0, "plan_profile": "10送10派5"}]
        },
        track_dir=track_dir,
    )
    assert len(st["positions"]) == 1
    assert st["buy_paused"] is False
    assert st["unit_nav"] == pytest.approx(nav_before_div, abs=0.005)
    assert any(t["side"] == "DIVIDEND" for t in res2["trades_today"])

    # 5. Simulate >15% drawdown breach & maintainer unlock
    st["unit_nav"] = 0.82
    st["peak_unit_nav"] = 1.00
    st["current_drawdown_pct"] = 0.18
    st["buy_paused"] = True
    audit = unlock_public_track_drawdown(st, reason="维护者复盘完成恢复验证", as_of_date="2026-12-28", track_dir=track_dir)
    assert st["buy_paused"] is False
    assert st["peak_unit_nav"] == 0.82
    assert audit["side"] == "SYNC_AUDIT"

    # Fix #12: stale Day T pending BUY order must NOT execute on Day T+1 if Day T afterhours was skipped
    st_stale = init_public_track_state(as_of_date="2026-12-23")
    set_public_pending_orders(
        st_stale,
        [
            {
                "order_id": "2026-12-24:BUY:600101",
                "trade_date": "2026-12-24",
                "side": "BUY",
                "code": "600101",
                "name": "过期挂单股",
                "board_code": "BK1",
                "board_name": "半导体",
                "slot_weight": 0.50,
                "score": 88.0,
                "ma5": 9.80,
                "ref_price": 10.00,
                "max_buy_price": 10.50,
                "stop_loss": 9.50,
                "take_profit": 10.80,
                "reason": "昨日未结算挂单",
            }
        ],
        target_trade_date="2026-12-24",
    )
    res_stale = settle_public_verification_track(
        st_stale,
        target_trade_date="2026-12-25",
        daily_bars_by_code={
            "600101": {"open": 10.0, "high": 10.2, "low": 9.9, "close": 10.1, "prev_close": 10.0, "volume_lots": 50000, "amount_yuan": 5e8}
        },
        benchmark_closes={"000001": 3400.0},
        benchmark_prev_closes={"000001": 3400.0},
        account_cfg=cfg,
        settings_cfg=settings,
    )
    assert st_stale["positions"] == []
    assert st_stale["pending_orders"] == []
    assert any(v["code"] == "600101" and "过期" in v["reason"] for v in res_stale["voided_orders"])


def test_public_track_midday_and_close_decision_coexistence_and_no_lookahead() -> None:
    from ashare.account.paper import (
        init_public_track_state,
        select_public_track_orders,
        set_public_pending_orders,
        settle_public_verification_track,
    )

    cfg = load_account_config()
    settings = load_settings()

    # 1. Midday picks 1 stock (BK1); close_decision MUST preserve midday pending order,
    #    avoid same board BK1, and fill ONLY the remaining 1 slot (BK2)
    st = init_public_track_state(as_of_date="2026-12-24")
    mid_cands = [
        {
            "code": "600501", "name": "午盘龙头A", "board_code": "BK1", "board_name": "半导体",
            "board_stage": "走强", "score": 88.0, "ma5": 10.20, "ref_price": 10.50,
            "prev_close": 10.00, "headroom_to_limit": 0.05, "max_buy_price": 10.66,
            "stop_loss": 10.08, "take_profit": 11.34, "abandon_rule": "13:00超上限放弃",
            "reason": "半导体走强，站稳均价线", "qualifies_public_rules": True, "rule_block_reasons": [],
        }
    ]
    sel_mid = select_public_track_orders(
        state=st,
        target_trade_date="2026-12-25",
        now_time_bj="11:35:00",
        sentiment={"applicable": True, "score": 66.0, "metrics": {"zb_rate_pct": 20.0, "vol_ratio_20d": 1.15}},
        public_candidates=mid_cands,
        board_lookup={},
        live_position_quotes={},
        account_cfg=cfg,
        settings_cfg=settings,
        slot="midday",
    )
    assert len(sel_mid["buy_signals"]) == 1
    assert sel_mid["buy_signals"][0]["source_slot"] == "midday"
    set_public_pending_orders(st, sel_mid["buy_signals"], target_trade_date="2026-12-25", source_slot="midday")

    # 14:30 candidates include same-board BK1 (#1), BK2 (#2), BK3 (#3)
    cls_cands = [
        {
            "code": "600509", "name": "同板块BK1股", "board_code": "BK1", "board_name": "半导体",
            "board_stage": "走强", "score": 92.0, "ma5": 10.0, "ref_price": 10.20,
            "prev_close": 9.90, "headroom_to_limit": 0.07, "max_buy_price": 10.35,
            "stop_loss": 9.89, "take_profit": 11.02, "abandon_rule": "14:50前破5日线放弃",
            "reason": "同板块", "qualifies_public_rules": True, "rule_block_reasons": [],
        },
        {
            "code": "600502", "name": "尾盘龙头B", "board_code": "BK2", "board_name": "电力",
            "board_stage": "刚启动", "score": 85.0, "ma5": 10.00, "ref_price": 10.20,
            "prev_close": 9.90, "headroom_to_limit": 0.07, "max_buy_price": 10.35,
            "stop_loss": 9.89, "take_profit": 11.02, "abandon_rule": "14:50前破5日线放弃",
            "reason": "电力启动", "qualifies_public_rules": True, "rule_block_reasons": [],
        },
        {
            "code": "600503", "name": "尾盘备选C", "board_code": "BK3", "board_name": "化工",
            "board_stage": "刚启动", "score": 83.0, "ma5": 10.00, "ref_price": 10.20,
            "prev_close": 9.90, "headroom_to_limit": 0.07, "max_buy_price": 10.35,
            "stop_loss": 9.89, "take_profit": 11.02, "abandon_rule": "14:50前破5日线放弃",
            "reason": "化工启动", "qualifies_public_rules": True, "rule_block_reasons": [],
        },
    ]
    sel_cls = select_public_track_orders(
        state=st,
        target_trade_date="2026-12-25",
        now_time_bj="14:30:00",
        sentiment={"applicable": True, "score": 62.0, "metrics": {"zb_rate_pct": 25.0, "vol_ratio_20d": 1.05}},
        public_candidates=cls_cands,
        board_lookup={},
        live_position_quotes={},
        account_cfg=cfg,
        settings_cfg=settings,
        slot="close_decision",
    )
    # Only 1 remaining slot -> picks 600502 (BK2), skips BK1 duplicate and BK3 (slot full)
    assert [o["code"] for o in sel_cls["buy_signals"]] == ["600502"]
    assert sel_cls["buy_signals"][0]["source_slot"] == "close_decision"
    set_public_pending_orders(st, sel_cls["buy_signals"], target_trade_date="2026-12-25", source_slot="close_decision")
    # Both midday and close_decision pending orders MUST coexist!
    assert {(o["code"], o["source_slot"]) for o in st["pending_orders"]} == {
        ("600501", "midday"),
        ("600502", "close_decision"),
    }

    # 2. Anti-lookahead EOD settlement:
    #    Neither 600501 (midday) nor 600502 (close_decision) is retroactively cancelled by 15:00 close < ma5!
    res_eod = settle_public_verification_track(
        st,
        target_trade_date="2026-12-25",
        daily_bars_by_code={
            "600501": {"open": 10.10, "high": 10.55, "low": 9.90, "close": 9.95, "prev_close": 10.00, "volume_lots": 50000, "amount_yuan": 5e8},
            "600502": {"open": 10.05, "high": 10.25, "low": 9.80, "close": 9.85, "prev_close": 9.90, "volume_lots": 50000, "amount_yuan": 5e8},
        },
        zt_codes=[],
        benchmark_closes={"000001": 3400.0},
        benchmark_prev_closes={"000001": 3400.0},
        account_cfg=cfg,
        settings_cfg=settings,
    )
    assert [p["code"] for p in st["positions"]] == ["600501", "600502"]
    assert all(p["sellable"] is False for p in st["positions"])  # T+1 strictly locked
    assert any(t["code"] == "600501" and t["trigger_source"] == "midday" for t in res_eod["trades_today"])
    assert any(t["code"] == "600502" and t["trigger_source"] == "close_decision" for t in res_eod["trades_today"])

    # 3. Full-position midday (2 distinct-board stocks) leaves 0 slots at 14:30
    st_full = init_public_track_state(as_of_date="2026-12-24")
    sel_mid2 = select_public_track_orders(
        state=st_full,
        target_trade_date="2026-12-25",
        now_time_bj="11:35:00",
        sentiment={"applicable": True, "score": 68.0, "metrics": {"zb_rate_pct": 18.0, "vol_ratio_20d": 1.2}},
        public_candidates=[mid_cands[0], cls_cands[1]],
        board_lookup={},
        live_position_quotes={},
        account_cfg=cfg,
        settings_cfg=settings,
        slot="midday",
    )
    assert [o["code"] for o in sel_mid2["buy_signals"]] == ["600501", "600502"]
    set_public_pending_orders(st_full, sel_mid2["buy_signals"], target_trade_date="2026-12-25", source_slot="midday")
    sel_cls_after_full = select_public_track_orders(
        state=st_full,
        target_trade_date="2026-12-25",
        now_time_bj="14:30:00",
        sentiment={"applicable": True, "score": 68.0, "metrics": {"zb_rate_pct": 18.0, "vol_ratio_20d": 1.2}},
        public_candidates=[cls_cands[2]],
        board_lookup={},
        live_position_quotes={},
        account_cfg=cfg,
        settings_cfg=settings,
        slot="close_decision",
    )
    assert sel_cls_after_full["buy_signals"] == []
    assert any("满仓" in r for r in sel_cls_after_full["buy_blocked_reasons"])

    # 4. Midday anti-washout SELL on old position + close_decision does NOT duplicate SELL
    st_sell = init_public_track_state(as_of_date="2026-12-24")
    st_sell["cash_weight"] = 0.0
    st_sell["positions"] = [
        {
            "code": "600101", "name": "逆势老仓", "board_code": "BK1", "board_name": "半导体",
            "weight_shares": 0.05, "sellable": True, "avg_cost": 10.0, "buy_date": "2026-12-24",
            "last_close": 10.0, "stop_loss": 9.40, "take_profit": 10.80,
            "pending_sell_rollover": False, "rollover_reason": "",
        },
        {
            "code": "600102", "name": "走弱老仓", "board_code": "BK1", "board_name": "半导体",
            "weight_shares": 0.05, "sellable": True, "avg_cost": 10.0, "buy_date": "2026-12-24",
            "last_close": 10.0, "stop_loss": 9.40, "take_profit": 10.80,
            "pending_sell_rollover": False, "rollover_reason": "",
        },
    ]
    b_retreat = {"BK1": {"board_name": "半导体", "stage": "退潮", "in_top20": True, "excess_pct": -1.2}}
    q_mid = {
        "600101": {"price": 10.25, "open": 10.05, "high": 10.30, "low": 10.00, "prev_close": 10.00, "pct_chg": 2.5, "volume_lots": 10000.0, "amount_yuan": 10150000.0, "suspended": False},
        "600102": {"price": 9.85, "open": 10.00, "high": 10.05, "low": 9.80, "prev_close": 10.00, "pct_chg": -1.5, "volume_lots": 10000.0, "amount_yuan": 9950000.0, "suspended": False},
    }
    sel_mid_sell = select_public_track_orders(
        state=st_sell,
        target_trade_date="2026-12-25",
        now_time_bj="11:35:00",
        sentiment={"applicable": True, "score": 50.0, "metrics": {"zb_rate_pct": 30.0, "vol_ratio_20d": 1.0}},
        public_candidates=[],
        board_lookup=b_retreat,
        live_position_quotes=q_mid,
        account_cfg=cfg,
        settings_cfg=settings,
        slot="midday",
    )
    assert [s["code"] for s in sel_mid_sell["sell_signals"]] == ["600102"]
    set_public_pending_orders(st_sell, sel_mid_sell["sell_signals"], target_trade_date="2026-12-25", source_slot="midday")
    sel_cls_sell = select_public_track_orders(
        state=st_sell,
        target_trade_date="2026-12-25",
        now_time_bj="14:30:00",
        sentiment={"applicable": True, "score": 50.0, "metrics": {"zb_rate_pct": 30.0, "vol_ratio_20d": 1.0}},
        public_candidates=[],
        board_lookup=b_retreat,
        live_position_quotes=q_mid,
        account_cfg=cfg,
        settings_cfg=settings,
        slot="close_decision",
    )
    # 600102 already queued at midday -> NOT duplicated; 600101 retreats at 14:30
    assert [s["code"] for s in sel_cls_sell["sell_signals"]] == ["600101"]


def test_public_track_and_paper_trailing_ma10_defensive_1slot_and_cooldown_restart(tmp_path: Path) -> None:
    from ashare.account.paper import (
        init_public_track_state,
        select_public_track_orders,
        settle_public_verification_track,
    )

    cfg = load_account_config()
    settings = load_settings()

    # 1. Legacy position migration (no peak_price / trailing_stage) + causal EOD trailing ratchet + next-day trailing_profit
    st = init_public_track_state(as_of_date="2026-12-10")
    st["cash_weight"] = 0.50
    st["positions"] = [
        {
            "code": "600101",
            "name": "主升浪龙头",
            "board_code": "BK1",
            "board_name": "半导体",
            "weight_shares": 0.05,
            "sellable": True,
            "avg_cost": 10.00,
            "buy_date": "2026-12-09",
            "last_close": 10.00,
            "stop_loss": 9.50,
            "take_profit": 0.0,
            "pending_sell_rollover": False,
            "rollover_reason": "",
        }
    ]
    # Day 1: surges to high 11.20 (+12% -> trailing_1 stop = max(10.20, 11.20*0.93=10.42) = 10.42 at EOD for NEXT day)
    # Intraday low 10.30 MUST NOT trigger today's newly ratcheted 10.42 (strictly causal!)
    res_d1 = settle_public_verification_track(
        st,
        target_trade_date="2026-12-11",
        daily_bars_by_code={
            "600101": {"open": 10.10, "high": 11.20, "low": 10.30, "close": 11.10, "prev_close": 10.00, "ma10": 10.00, "volume_lots": 50000, "amount_yuan": 5e8}
        },
        benchmark_closes={"000001": 3400.0},
        benchmark_prev_closes={"000001": 3400.0},
        account_cfg=cfg,
        settings_cfg=settings,
        market_regime={"regime": "attack", "regime_code": 2},
        sentiment_score=65.0,
    )
    assert len(st["positions"]) == 1
    assert st["positions"][0]["peak_price"] == 11.20
    assert st["positions"][0]["trailing_stage"] == "trailing_1"
    assert st["positions"][0]["stop_loss"] == 10.42
    assert res_d1["trades_today"] == []

    # Day 2: dips intraday to 10.35 <= 10.42 -> exits as trailing_profit!
    res_d2 = settle_public_verification_track(
        st,
        target_trade_date="2026-12-14",
        daily_bars_by_code={
            "600101": {"open": 10.90, "high": 10.95, "low": 10.35, "close": 10.50, "prev_close": 11.10, "ma10": 10.20, "volume_lots": 50000, "amount_yuan": 5e8}
        },
        benchmark_closes={"000001": 3400.0},
        account_cfg=cfg,
        settings_cfg=settings,
        market_regime={"regime": "attack", "regime_code": 2},
        sentiment_score=65.0,
    )
    assert st["positions"] == []
    assert res_d2["trades_today"][0]["trigger_source"] == "trailing_profit"

    # 2. Causal MA10 close exit: Day 1 EOD marks pending_sell_rollover=True; Day 2 09:30 open executes rollover_sell!
    st_ma = init_public_track_state(as_of_date="2026-12-10")
    st_ma["cash_weight"] = 0.50
    st_ma["positions"] = [
        {
            "code": "600102", "name": "破线股", "board_code": "BK1", "board_name": "半导体",
            "weight_shares": 0.05, "sellable": True, "avg_cost": 10.00, "buy_date": "2026-12-09",
            "last_close": 10.00, "peak_price": 10.20, "trailing_stage": "initial",
            "stop_loss": 9.40, "take_profit": 0.0, "pending_sell_rollover": False, "rollover_reason": "",
        }
    ]
    res_ma = settle_public_verification_track(
        st_ma,
        target_trade_date="2026-12-11",
        daily_bars_by_code={
            "600102": {"open": 9.95, "high": 10.00, "low": 9.60, "close": 9.65, "prev_close": 10.00, "ma10": 9.80, "volume_lots": 50000, "amount_yuan": 5e8}
        },
        benchmark_closes={"000001": 3400.0},
        account_cfg=cfg,
        settings_cfg=settings,
        market_regime={"regime": "attack", "regime_code": 2},
        sentiment_score=60.0,
    )
    assert len(st_ma["positions"]) == 1
    assert st_ma["positions"][0]["pending_sell_rollover"] is True
    assert "10日线" in st_ma["positions"][0]["rollover_reason"]
    assert res_ma["trades_today"] == []
    res_ma_d2 = settle_public_verification_track(
        st_ma,
        target_trade_date="2026-12-14",
        daily_bars_by_code={
            "600102": {"open": 9.55, "high": 9.70, "low": 9.50, "close": 9.60, "prev_close": 9.65, "ma10": 9.78, "volume_lots": 50000, "amount_yuan": 5e8}
        },
        benchmark_closes={"000001": 3400.0},
        account_cfg=cfg,
        settings_cfg=settings,
        market_regime={"regime": "attack", "regime_code": 2},
        sentiment_score=60.0,
    )
    assert st_ma["positions"] == []
    assert res_ma_d2["trades_today"][0]["trigger_source"] == "rollover_sell"
    assert "10日线" in res_ma_d2["trades_today"][0]["reason"]

    # 3. 4-index caution/bear blocks buys; 8% drawdown caps public_track to 1 slot with 0.50 weight (Revised Option A)
    cand_pair = [
        {
            "code": "600201", "name": "龙A", "board_code": "BK1", "board_name": "半导体",
            "board_stage": "走强", "score": 90.0, "ma5": 10.0, "ref_price": 10.20, "prev_close": 10.0,
            "headroom_to_limit": 0.08, "max_buy_price": 10.35, "stop_loss": 9.80, "take_profit": 0.0,
            "breakeven_trigger_price": 10.81, "abandon_rule": "破5日线放弃", "reason": "半导体走强",
            "qualifies_public_rules": True, "rule_block_reasons": [],
        },
        {
            "code": "600202", "name": "龙B", "board_code": "BK2", "board_name": "电力",
            "board_stage": "走强", "score": 88.0, "ma5": 10.0, "ref_price": 10.20, "prev_close": 10.0,
            "headroom_to_limit": 0.08, "max_buy_price": 10.35, "stop_loss": 9.80, "take_profit": 0.0,
            "breakeven_trigger_price": 10.81, "abandon_rule": "破5日线放弃", "reason": "电力走强",
            "qualifies_public_rules": True, "rule_block_reasons": [],
        },
    ]
    st_def = init_public_track_state(as_of_date="2026-12-10")
    st_def["cash_weight"] = 0.90
    st_def["unit_nav"] = 0.90
    st_def["peak_unit_nav"] = 1.00
    st_def["all_time_peak_unit_nav"] = 1.00
    st_def["current_drawdown_pct"] = 0.10

    sel_caut = select_public_track_orders(
        state=st_def, target_trade_date="2026-12-11", now_time_bj="14:30:00",
        sentiment={"score": 65.0}, public_candidates=cand_pair, board_lookup={},
        live_position_quotes={}, account_cfg=cfg, settings_cfg=settings,
        market_regime={"regime": "caution", "regime_code": 1},
    )
    assert sel_caut["buy_signals"] == []
    assert any("20日线" in r for r in sel_caut["buy_blocked_reasons"])

    sel_def = select_public_track_orders(
        state=st_def, target_trade_date="2026-12-11", now_time_bj="14:30:00",
        sentiment={"score": 65.0}, public_candidates=cand_pair, board_lookup={},
        live_position_quotes={}, account_cfg=cfg, settings_cfg=settings,
        market_regime={"regime": "attack", "regime_code": 2},
    )
    assert [o["code"] for o in sel_def["buy_signals"]] == ["600201"]
    assert sel_def["buy_signals"][0]["slot_weight"] == 0.50

    # 4. 15% drawdown pause -> trigger day pause_trading_days=0 -> 9 days stays paused -> day 10 caution stays paused -> day 11 low sentiment stays paused -> day 12 attack + sentiment>=50 auto RISK_RESUME resetting cycle peak while preserving all_time_peak_unit_nav!
    st_cd = init_public_track_state(as_of_date="2026-11-30")
    st_cd["cash_weight"] = 0.80
    st_cd["unit_nav"] = 0.80
    st_cd["peak_unit_nav"] = 1.00
    st_cd["all_time_peak_unit_nav"] = 1.00
    res_p0 = settle_public_verification_track(
        st_cd, target_trade_date="2026-12-01", daily_bars_by_code={}, benchmark_closes={"000001": 3400.0},
        account_cfg=cfg, settings_cfg=settings, market_regime={"regime": "attack", "regime_code": 2}, sentiment_score=60.0,
    )
    assert st_cd["buy_paused"] is True
    assert st_cd["pause_trading_days"] == 0
    assert st_cd["pause_events_count"] == 1
    assert any(t["side"] == "RISK_PAUSE" for t in res_p0["trades_today"])

    for d_i in range(2, 11):  # 9 trading days (days 1..9)
        settle_public_verification_track(
            st_cd, target_trade_date=f"2026-12-{d_i:02d}", daily_bars_by_code={}, benchmark_closes={"000001": 3400.0},
            account_cfg=cfg, settings_cfg=settings, market_regime={"regime": "attack", "regime_code": 2}, sentiment_score=65.0,
        )
    assert st_cd["buy_paused"] is True
    assert st_cd["pause_trading_days"] == 9

    settle_public_verification_track(
        st_cd, target_trade_date="2026-12-11", daily_bars_by_code={}, benchmark_closes={"000001": 3400.0},
        account_cfg=cfg, settings_cfg=settings, market_regime={"regime": "caution", "regime_code": 1}, sentiment_score=65.0,
    )
    assert st_cd["buy_paused"] is True
    assert st_cd["pause_trading_days"] == 10

    settle_public_verification_track(
        st_cd, target_trade_date="2026-12-12", daily_bars_by_code={}, benchmark_closes={"000001": 3400.0},
        account_cfg=cfg, settings_cfg=settings, market_regime={"regime": "attack", "regime_code": 2}, sentiment_score=48.0,
    )
    assert st_cd["buy_paused"] is True

    res_resume = settle_public_verification_track(
        st_cd, target_trade_date="2026-12-13", daily_bars_by_code={}, benchmark_closes={"000001": 3400.0},
        account_cfg=cfg, settings_cfg=settings, market_regime={"regime": "attack", "regime_code": 2}, sentiment_score=52.0,
    )
    assert st_cd["buy_paused"] is False
    assert st_cd["pause_trading_days"] == 0
    assert st_cd["resume_events_count"] == 1
    assert st_cd["peak_unit_nav"] == pytest.approx(0.80, abs=1e-6)
    assert st_cd["all_time_peak_unit_nav"] == pytest.approx(1.00, abs=1e-6)
    assert st_cd["global_drawdown_pct"] == pytest.approx(0.20, abs=1e-4)
    assert any(t["side"] == "RISK_RESUME" for t in res_resume["trades_today"])

