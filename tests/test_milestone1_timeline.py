"""Milestone 1 Task 1.2 RED->GREEN tests: m1 parsing, Path A/B, exchange phases, truncation invariance, dual-path blindness."""

from __future__ import annotations

import copy
from typing import Any

from ashare.account.paper import (
    init_public_track_state,
    select_public_track_orders,
    set_public_pending_orders,
    settle_public_verification_track,
)
from ashare.config import load_account_config, load_settings
from ashare.engine.intraday_sim import (
    EXPECTED_M1_HHMMS,
    first_eligible_continuous_hhmm,
    parse_tx_m1_rows,
    resolve_order_fill_from_m1,
    simulate_position_day_m1,
)


def _make_full_day_m1_bars(
    base_price: float = 10.00,
    *,
    open_auction_px: float | None = None,
    overrides: dict[str, tuple[float, float, float, float, int]] | None = None,
    vol_lots: int = 500,
) -> list[list[Any]]:
    """Build a complete 241-bar canonical [hhmm, open, high, low, close, vol_lots] day."""
    ov = overrides or {}
    bars: list[list[Any]] = []
    for hhmm in EXPECTED_M1_HHMMS:
        if hhmm in ov:
            o, h, l, c, v = ov[hhmm]
            bars.append([hhmm, o, h, l, c, v])
        elif hhmm == "0930":
            px = open_auction_px if open_auction_px is not None else base_price
            bars.append([hhmm, px, px, px, px, vol_lots])
        else:
            bars.append([hhmm, base_price, base_price, base_price, base_price, vol_lots])
    return bars


def test_parse_tx_m1_rows_converts_600000_0931_and_allows_positive_1458() -> None:
    """Real sh600000 & sz000001 samples: [0,1,3,4,2,5] conversion & positive 1458 volume allowed."""
    raw_600000 = [
        ["202612251500", "10.95", "10.96", "10.97", "10.94", "1000.00"],  # prior day -> filtered out
        ["202612280930", "10.97", "10.97", "10.97", "10.97", "2224.00"],
        ["202612280931", "10.94", "10.95", "10.98", "10.93", "14023.00"],
        ["202612280931", "10.94", "10.95", "10.98", "10.93", "14023.00"],  # duplicate -> deduplicated
        ["202612281457", "11.08", "11.08", "11.09", "11.07", "1051.00"],
        ["202612281458", "11.08", "11.08", "11.08", "11.08", "1.00"],  # positive 1458 volume MUST NOT fail or drop!
        ["202612281459", "11.08", "11.08", "11.08", "11.08", "0.00"],
        ["202612281500", "11.08", "11.10", "11.10", "11.08", "12457.00"],
    ]
    parsed = parse_tx_m1_rows(raw_600000, expected_trade_date="2026-12-28")
    assert parsed["ok"] is True
    assert parsed["trade_date"] == "2026-12-28"
    by_hhmm = {b[0]: b for b in parsed["bars"]}
    assert by_hhmm["0931"] == ["0931", 10.94, 10.98, 10.93, 10.95, 14023]
    assert by_hhmm["1458"] == ["1458", 11.08, 11.08, 11.08, 11.08, 1]
    assert parsed["complete"] is False  # only 6 of 241 bars supplied
    assert len(parsed["missing_hhmms"]) == 241 - 6
    assert "1300" not in EXPECTED_M1_HHMMS
    assert len(EXPECTED_M1_HHMMS) == 241

    # Inverted OHLC envelope MUST fail validation
    bad_raw = [["202612280931", "10.94", "10.95", "10.90", "10.98", "100.00"]]
    bad_res = parse_tx_m1_rows(bad_raw, expected_trade_date="2026-12-28")
    assert bad_res["ok"] is False


def test_first_eligible_continuous_hhmm_boundaries() -> None:
    """Right-endpoint convention: 14:40:59 -> 1442; 12:54:00 -> 1301; 14:56:00 -> 1457; 14:56:01 -> None."""
    assert first_eligible_continuous_hhmm("14:40:59") == "1442"
    assert first_eligible_continuous_hhmm("14:40:00") == "1441"
    assert first_eligible_continuous_hhmm("12:54:00") == "1301"
    assert first_eligible_continuous_hhmm("13:00:00") == "1301"
    assert first_eligible_continuous_hhmm("13:00:01") == "1302"
    assert first_eligible_continuous_hhmm("14:56:00") == "1457"
    assert first_eligible_continuous_hhmm("14:56:01") is None


def test_path_a_1020_stoploss_vs_path_b_1301_sell_and_insufficient_evidence() -> None:
    """Exact reviewer counterexample: identical daily OHLC & checkpoint windows, opposite exit causes."""
    common_ov = {
        "0930": (10.00, 10.00, 10.00, 10.00, 500),
        "1100": (10.10, 10.10, 10.10, 10.10, 500),
        "1301": (10.20, 10.20, 10.20, 10.20, 500),
        "1315": (10.30, 10.30, 10.30, 10.30, 500),
        "1430": (10.20, 10.20, 10.20, 10.20, 500),
        "1500": (10.20, 10.20, 10.20, 10.20, 500),
    }
    bars_a = _make_full_day_m1_bars(
        10.10,
        overrides={
            **common_ov,
            "1020": (9.60, 9.60, 9.40, 9.45, 500),
            "1340": (10.40, 10.40, 10.35, 10.38, 500),
        },
    )
    bars_b = _make_full_day_m1_bars(
        10.10,
        overrides={
            **common_ov,
            "1020": (10.40, 10.40, 10.35, 10.38, 500),
            "1340": (9.60, 9.60, 9.40, 9.45, 500),
        },
    )
    sell_orders = [
        {
            "order_id": "2026-12-28:SELL:600519:O01",
            "side": "SELL",
            "source_slot": "midday",
            "effective_start_ts": "13:00:00",
            "exec_end_ts": "13:15:00",
            "shares": 100,
            "reason": "午盘板块转弱卖出",
        }
    ]

    res_a = simulate_position_day_m1(
        bars_a,
        stop_loss=9.50,
        take_profit=0.0,
        sellable_shares=100,
        pending_sell_rollover=False,
        sell_orders=sell_orders,
        limit_down=9.00,
        limit_up=11.00,
        slip=0.001,
    )
    res_b = simulate_position_day_m1(
        bars_b,
        stop_loss=9.50,
        take_profit=0.0,
        sellable_shares=100,
        pending_sell_rollover=False,
        sell_orders=sell_orders,
        limit_down=9.00,
        limit_up=11.00,
        slip=0.001,
    )
    assert res_a["pricing_basis"] == "minute_sim"
    assert res_b["pricing_basis"] == "minute_sim"
    assert res_a["fills"][0]["trigger_source"] == "stop_loss"
    assert res_a["fills"][0]["exec_time_bj"] == "10:20:00"
    assert res_b["fills"][0]["trigger_source"] == "midday"
    assert res_b["fills"][0]["exec_time_bj"] == "13:01:00"

    # Deleting out-of-window bars MUST report insufficient_evidence (NOT claim minute_sim!)
    partial_bars = [b for b in bars_a if b[0] in ("0930", "1301", "1315", "1430", "1500")]
    res_partial = simulate_position_day_m1(
        partial_bars,
        stop_loss=9.50,
        take_profit=0.0,
        sellable_shares=100,
        pending_sell_rollover=False,
        sell_orders=sell_orders,
        limit_down=9.00,
        limit_up=11.00,
        slip=0.001,
    )
    assert res_partial["pricing_basis"] == "insufficient_evidence"


def test_auction_phases_1457_stoploss_1458_blocked_volume_and_path_ambiguous() -> None:
    # 1. Stop-loss triggered by opening price MUST execute on 0931 (continuous), NOT backfilled into 0930 call auction!
    bars_gap = _make_full_day_m1_bars(
        9.40,
        open_auction_px=9.40,
        overrides={"0931": (9.35, 9.45, 9.30, 9.38, 500)},
    )
    r_gap = simulate_position_day_m1(
        bars_gap,
        stop_loss=9.50,
        take_profit=0.0,
        sellable_shares=100,
        pending_sell_rollover=False,  # NOT pre-submitted rollover!
        sell_orders=[],
        limit_down=9.00,
        limit_up=11.00,
        slip=0.001,
    )
    assert r_gap["fills"][0]["exec_time_bj"] == "09:31:00"
    assert r_gap["fills"][0]["raw_price"] == 9.35

    # Pre-submitted rollover DOES execute in 09:15-09:25 opening call auction (0930 bar)
    r_roll = simulate_position_day_m1(
        bars_gap,
        stop_loss=9.50,
        take_profit=0.0,
        sellable_shares=100,
        pending_sell_rollover=True,
        sell_orders=[],
        limit_down=9.00,
        limit_up=11.00,
        slip=0.001,
    )
    assert r_roll["fills"][0]["exec_time_bj"] == "09:25:00"
    assert r_roll["fills"][0]["trigger_source"] == "rollover_sell"

    # 2. Existing position stop-loss MUST check 1457 bar; 1458 with positive vol=98 MUST NEVER trigger continuous fill!
    bars_1457 = _make_full_day_m1_bars(
        10.00,
        overrides={"1457": (9.80, 9.85, 9.45, 9.50, 500)},
    )
    r_1457 = simulate_position_day_m1(
        bars_1457,
        stop_loss=9.50,
        take_profit=0.0,
        sellable_shares=100,
        pending_sell_rollover=False,
        sell_orders=[],
        limit_down=9.00,
        limit_up=11.00,
        slip=0.001,
    )
    assert len(r_1457["fills"]) == 1
    assert r_1457["fills"][0]["exec_time_bj"] == "14:57:00"

    bars_1458_only = _make_full_day_m1_bars(
        10.00,
        overrides={"1458": (9.40, 9.40, 9.40, 9.40, 98)},
    )
    r_1458 = simulate_position_day_m1(
        bars_1458_only,
        stop_loss=9.50,
        take_profit=0.0,
        sellable_shares=100,
        pending_sell_rollover=False,
        sell_orders=[],
        limit_down=9.00,
        limit_up=11.00,
        slip=0.001,
    )
    assert r_1458["fills"] == []

    # 3. Single minute covering BOTH stop_loss and take_profit -> conservative stop_loss + path_ambiguous=True
    bars_ambig = _make_full_day_m1_bars(
        10.00,
        overrides={"1015": (10.00, 10.90, 9.40, 10.00, 500)},
    )
    r_ambig = simulate_position_day_m1(
        bars_ambig,
        stop_loss=9.50,
        take_profit=10.80,
        sellable_shares=100,
        pending_sell_rollover=False,
        sell_orders=[],
        limit_down=9.00,
        limit_up=11.00,
        slip=0.001,
    )
    assert r_ambig["fills"][0]["trigger_source"] == "stop_loss"
    assert r_ambig["fills"][0]["path_ambiguous"] is True

    # 4. Volume sufficiency (1 lot bar cannot fill 900-share buy) & slippage exceeding max_buy_price (10.00 + 0.1% = 10.01 > 10.00)
    bars_low_vol = _make_full_day_m1_bars(10.00, vol_lots=1)
    r_vol = resolve_order_fill_from_m1(
        bars_low_vol,
        side="BUY",
        effective_start_ts="14:32:00",
        exec_end_ts="14:56:00",
        order_shares=900,
        max_buy_price=10.15,
        limit_down=9.00,
        limit_up=11.00,
        slip=0.001,
    )
    assert r_vol["order_status"] == "INSUFFICIENT_BAR_VOLUME"

    bars_cap = _make_full_day_m1_bars(10.00, vol_lots=500)
    r_cap = resolve_order_fill_from_m1(
        bars_cap,
        side="BUY",
        effective_start_ts="14:32:00",
        exec_end_ts="14:56:00",
        order_shares=100,
        max_buy_price=10.00,
        limit_down=9.00,
        limit_up=11.00,
        slip=0.001,
    )
    assert r_cap["order_status"] == "ABOVE_MAX_BUY"


def test_filled_1432_buy_not_voided_on_1500_drop_below_ma5_and_truncation_invariance() -> None:
    """Filled 14:33 buy MUST NOT be retroactively cancelled when 15:00 close drops below MA5; truncation invariant."""
    settings = load_settings()
    account_cfg = load_account_config()
    bars_drop = _make_full_day_m1_bars(
        10.00,
        overrides={
            "1433": (10.00, 10.02, 9.99, 10.01, 500),
            "1455": (9.75, 9.76, 9.70, 9.72, 500),
            "1500": (9.70, 9.70, 9.70, 9.70, 500),
        },
    )
    state_full = init_public_track_state(as_of_date="2026-12-25")
    order = {
        "order_id": "2026-12-28:BUY:600519:O01",
        "trade_date": "2026-12-28",
        "source_slot": "close_decision",
        "signal_time_bj": "14:30:00",
        "compute_done_time_bj": "14:30:30",
        "effective_start_ts": "14:32:00",
        "exec_end_ts": "14:56:00",
        "side": "BUY",
        "code": "600519",
        "name": "贵州茅台",
        "board_code": "BK0001",
        "board_name": "白酒",
        "slot_weight": 0.50,
        "score": 85.0,
        "ma5": 9.90,  # 15:00 close 9.70 is BELOW ma5=9.90!
        "ref_price": 10.00,
        "max_buy_price": 10.15,
        "stop_loss": 9.50,
        "take_profit": 0.0,
        "reason": "尾盘买入",
    }
    set_public_pending_orders(state_full, [order], target_trade_date="2026-12-28", source_slot="close_decision")

    res_full = settle_public_verification_track(
        state_full,
        target_trade_date="2026-12-28",
        daily_bars_by_code={
            "600519": {
                "open": 10.00,
                "high": 10.02,
                "low": 9.70,
                "close": 9.70,
                "prev_close": 9.90,
                "volume_lots": 50000,
                "amount_yuan": 5e8,
                "m1_bars": bars_drop,
            }
        },
        benchmark_closes={"000001": 3500.0},
        account_cfg=account_cfg,
        settings_cfg=settings,
    )
    assert len(res_full["state"]["positions"]) == 1
    buy_trades = [t for t in res_full["trades_today"] if t["side"] == "BUY"]
    assert len(buy_trades) == 1
    assert buy_trades[0]["exec_time_bj"] == "14:33:00"
    assert buy_trades[0]["exec_price"] == 10.01
    assert buy_trades[0]["pricing_basis"] == "minute_sim"

    # Truncation invariance: alter every bar strictly AFTER 14:36 -> buy trade & post-buy cash MUST be identical!
    bars_alt = copy.deepcopy(bars_drop)
    for b in bars_alt:
        if b[0] > "1436":
            b[1] = b[2] = b[3] = b[4] = 10.60
    state_alt = init_public_track_state(as_of_date="2026-12-25")
    set_public_pending_orders(state_alt, [order], target_trade_date="2026-12-28", source_slot="close_decision")
    res_alt = settle_public_verification_track(
        state_alt,
        target_trade_date="2026-12-28",
        daily_bars_by_code={
            "600519": {
                "open": 10.00,
                "high": 10.60,
                "low": 9.99,
                "close": 10.60,
                "prev_close": 9.90,
                "volume_lots": 50000,
                "amount_yuan": 5e8,
                "m1_bars": bars_alt,
            }
        },
        benchmark_closes={"000001": 3500.0},
        account_cfg=account_cfg,
        settings_cfg=settings,
    )
    buy_alt = [t for t in res_alt["trades_today"] if t["side"] == "BUY"]
    assert buy_alt[0]["exec_time_bj"] == buy_trades[0]["exec_time_bj"]
    assert buy_alt[0]["exec_price"] == buy_trades[0]["exec_price"]
    assert buy_alt[0]["weight_shares"] == buy_trades[0]["weight_shares"]
    assert res_alt["state"]["cash_weight"] == res_full["state"]["cash_weight"]


def test_dual_path_midday_blindness_and_ledger_cash_nav_zero_drawdown() -> None:
    """Midday filled vs failed both known_at=20:30 -> 14:30 MUST be identical; 14:25:00 releases, 14:25:01 stays frozen."""
    settings = load_settings()
    account_cfg = load_account_config()
    # Account with 1 slot left (already holds 1 stock of weight 0.50, ledger cash_weight 0.50)
    base_state = init_public_track_state(as_of_date="2026-12-25")
    base_state["cash_weight"] = 0.50
    base_state["positions"] = [
        {
            "code": "600000",
            "name": "浦发银行",
            "board_code": "BK0010",
            "board_name": "银行",
            "weight_shares": 0.05,
            "sellable": True,
            "avg_cost": 10.0,
            "buy_date": "2026-12-24",
            "last_close": 10.0,
            "peak_price": 10.0,
            "trailing_stage": "initial",
            "stop_loss": 9.5,
            "take_profit": 0.0,
        }
    ]
    cands = [
        {
            "code": "600519",
            "name": "贵州茅台",
            "board_code": "BK0002",
            "board_name": "白酒",
            "score": 88.0,
            "ma5": 10.0,
            "ref_price": 10.2,
            "max_buy_price": 10.35,
            "stop_loss": 9.7,
            "take_profit": 0.0,
            "qualifies_public_rules": True,
            "reason": "尾盘候选",
        }
    ]
    sentiment = {"score": 65.0, "metrics": {"zb_rate_pct": 10.0, "vol_ratio_20d": 1.1}}
    regime = {"regime": "attack", "regime_code": 2}

    def _run_1430(actual_outcome: str, known_at_bj: str) -> dict[str, Any]:
        st = copy.deepcopy(base_state)
        st["pending_orders"] = [
            {
                "order_id": "2026-12-28:BUY:600036:O01",
                "trade_date": "2026-12-28",
                "source_slot": "midday",
                "side": "BUY",
                "code": "600036",
                "name": "招商银行",
                "board_code": "BK0003",
                "board_name": "银行2",
                "slot_weight": 0.50,
                "ref_price": 10.0,
                "max_buy_price": 10.15,
                "stop_loss": 9.5,
                "event_time_bj": "13:01:00",
                "known_at_bj": known_at_bj,
                "actual_outcome_hidden": actual_outcome,
            }
        ]
        return select_public_track_orders(
            state=st,
            target_trade_date="2026-12-28",
            now_time_bj="14:30:00",
            sentiment=sentiment,
            public_candidates=cands,
            board_lookup={},
            live_position_quotes={"600000": {"price": 10.0, "prev_close": 10.0, "suspended": False}},
            account_cfg=account_cfg,
            settings_cfg=settings,
            market_regime=regime,
            slot="close_decision",
        )

    # Path 1 (filled) vs Path 2 (failed), both known at 20:30:00 -> 14:30 MUST be 100% identical & frozen!
    p1 = _run_1430("FILLED", "20:30:00")
    p2 = _run_1430("ABOVE_MAX_BUY", "20:30:00")
    assert p1["buy_signals"] == []
    assert p2["buy_signals"] == []
    assert p1 == p2
    # Ledger NAV stays 1.0000 -> drawdown strictly 0.0 (freezing cash NEVER creates fake drawdown!)
    assert p1["live_unit_nav"] == 1.0
    assert p1["live_drawdown_pct"] == 0.0

    # Cutoff boundary: known_at_bj == 14:25:00 releases failed midday slot; 14:25:01 keeps frozen!
    p_rel = _run_1430("ABOVE_MAX_BUY", "14:25:00")
    p_frz = _run_1430("ABOVE_MAX_BUY", "14:25:01")
    assert len(p_rel["buy_signals"]) == 1
    assert p_rel["buy_signals"][0]["code"] == "600519"
    assert p_frz["buy_signals"] == []
