"""Comprehensive offline unit tests for Phase 2 engine (sentiment, boards, screener, reporting)."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from ashare.calendar import TradingCalendar
from ashare.config import load_account_config, load_settings
from ashare.engine.boards import (
    STAGE_OVERHEAT,
    STAGE_RETREAT,
    STAGE_STARTING,
    STAGE_STRENGTHENING,
    STAGE_WATCH,
    classify_board_stage,
    compute_board_history_stats,
    evaluate_boards,
    upsert_hot_history,
)
from ashare.engine.reporting import (
    BANNED_AI_PHRASES,
    assert_no_ai_cliches,
    check_verification_status,
    render_slot_report,
    trim_sections_to_budget,
)
from ashare.engine.screener import (
    calc_min_economic_amount,
    calc_single_order_size,
    calc_trade_levels,
    generate_close_decision_signals,
    roundtrip_fee_pct,
    score_stock_5dim,
    stage1_filter_candidates,
    stage2_screen_and_rank,
)
from ashare.engine.sentiment import (
    compute_market_sentiment,
    estimate_full_day_value,
    intraday_volume_fraction,
)


def test_u_shape_volume_curve_and_lunch_plateau() -> None:
    # Earlier than 09:35 -> None (no extrapolation)
    assert intraday_volume_fraction("2026-12-25 09:26:00") is None
    assert intraday_volume_fraction("2026-12-25 09:34:59") is None
    assert estimate_full_day_value(100.0, "09:26:00") == 100.0

    # Lunch plateau: 11:30, 11:35, 12:50, 13:00 MUST all return exact 0.58
    for ts in ("11:30:00", "2026-12-25 11:35:00", "2026-12-25 12:50:00", "13:00:00"):
        assert intraday_volume_fraction(ts) == pytest.approx(0.58, abs=1e-6)

    # Afternoon & closed
    assert intraday_volume_fraction("14:30:00") == pytest.approx(0.87, abs=1e-6)
    assert intraday_volume_fraction("15:00:00") == 1.0
    assert intraday_volume_fraction("15:30:00") == 1.0
    assert estimate_full_day_value(580.0, "11:35:00") == pytest.approx(1000.0, rel=1e-4)


def test_sentiment_slot_guard_bounds_and_zero_division() -> None:
    # Non-intraday slots must NOT force full-day sentiment score
    for slot in ("premarket", "auction", "weekend"):
        res = compute_market_sentiment(
            slot=slot, up_count=2000, down_count=2000, flat_count=100, zt_count=50, dt_count=5, zb_count=10
        )
        assert res["applicable"] is False
        assert res["score"] is None

    # Zero-division & missing optional sources -> clean neutral fallbacks
    zero_res = compute_market_sentiment(
        slot="midday",
        up_count=0,
        down_count=0,
        flat_count=0,
        zt_count=0,
        dt_count=0,
        zb_count=None,
        zb_available=False,
        max_lbc=0,
        lb2_plus_count=0,
        prev_zt_cnt=None,
        prev_zt_avg_pct=None,
        sh_sz_turnover_yuan=0.0,
        avg_20d_turnover_yuan=0.0,
        rz_5d_pct=None,
        quote_time_bj="11:35:00",
    )
    assert zero_res["applicable"] is True
    assert 0.0 <= zero_res["score"] <= 100.0
    assert zero_res["components"]["zb_rate_10"] == 5.0
    assert zero_res["components"]["prev_zt_8"] == 4.0
    assert zero_res["components"]["promo_7"] == 3.5
    assert zero_res["components"]["margin_10"] == 5.0

    # Strong bull vs freezing bear
    bull = compute_market_sentiment(
        slot="close_decision",
        up_count=4600,
        down_count=400,
        flat_count=50,
        zt_count=120,
        dt_count=1,
        zb_count=10,
        max_lbc=8,
        lb2_plus_count=25,
        prev_zt_cnt=50,
        prev_zt_avg_pct=4.5,
        sh_sz_turnover_yuan=1.5e12,
        avg_20d_turnover_yuan=1.0e12,
        rz_5d_pct=0.02,
        quote_time_bj="14:30:00",
    )
    assert bull["score"] >= 95.0


def test_board_stage_priority_and_hot_history_self_read_guard(tmp_path: Path) -> None:
    # Priority tree: 退潮 > 过热 > 走强 > 刚启动 > 震荡/观察
    # Simultaneously satisfies 过热 (5d + >=12% excess) AND 退潮 (dt_count >= 2) -> MUST be 退潮
    assert (
        classify_board_stage(
            pct_chg=1.5,
            excess_pct=1.0,
            consecutive_days=6,
            excess_5d_sum=15.0,
            zt_count=4,
            dt_count=2,
            zb_count=1,
            est_vol_ratio_5d=1.6,
            em_rank=2,
            rank_drop=0,
        )
        == STAGE_RETREAT
    )
    # 5 consecutive days with moderate excess (not overheated) -> intentionally 震荡/观察 (anti-chase)
    assert (
        classify_board_stage(
            pct_chg=1.5,
            excess_pct=1.2,
            consecutive_days=5,
            excess_5d_sum=8.0,
            zt_count=3,
            dt_count=0,
            zb_count=1,
            est_vol_ratio_5d=1.4,
            em_rank=3,
            rank_drop=0,
        )
        == STAGE_WATCH
    )
    # Overheated via broken-limit rate >= 45% (zt+zb >= 4)
    assert (
        classify_board_stage(
            pct_chg=2.0,
            excess_pct=1.5,
            consecutive_days=2,
            excess_5d_sum=4.0,
            zt_count=2,
            dt_count=0,
            zb_count=3,
            est_vol_ratio_5d=1.5,
            em_rank=2,
            rank_drop=0,
        )
        == STAGE_OVERHEAT
    )
    assert (
        classify_board_stage(
            pct_chg=3.0,
            excess_pct=2.2,
            consecutive_days=3,
            excess_5d_sum=5.0,
            zt_count=3,
            dt_count=0,
            zb_count=1,
            est_vol_ratio_5d=1.4,
            em_rank=1,
            rank_drop=-2,
        )
        == STAGE_STRENGTHENING
    )
    assert (
        classify_board_stage(
            pct_chg=2.5,
            excess_pct=1.8,
            consecutive_days=1,
            excess_5d_sum=1.8,
            zt_count=2,
            dt_count=0,
            zb_count=0,
            est_vol_ratio_5d=1.5,
            em_rank=4,
            rank_drop=None,
        )
        == STAGE_STARTING
    )

    # hot_history.csv self-read protection: same-day 14:30 row must NOT double consecutive_days at 20:30
    cal = TradingCalendar.load()
    hist_path = tmp_path / "hot_history.csv"
    upsert_hot_history(
        hist_path,
        [
            {"trade_date": "2026-12-24", "board_type": "concept", "board_code": "BK0917", "board_name": "半导体", "rank": 2, "pct_chg": 3.0, "excess_pct": 2.5, "limit_up_count": 3, "turnover_ratio_5d": 1.4, "ths_hot_hit": 1, "stage": STAGE_STARTING, "consecutive_days": 1},
            # Same-day 14:30 write:
            {"trade_date": "2026-12-25", "board_type": "concept", "board_code": "BK0917", "board_name": "半导体", "rank": 1, "pct_chg": 4.0, "excess_pct": 3.5, "limit_up_count": 4, "turnover_ratio_5d": 1.6, "ths_hot_hit": 1, "stage": STAGE_STRENGTHENING, "consecutive_days": 2},
        ],
    )
    from ashare.engine.boards import load_hot_history

    rows = load_hot_history(hist_path)
    stats = compute_board_history_stats(
        rows,
        board_type="concept",
        board_code="BK0917",
        target_trade_date="2026-12-25",
        today_rank=1,
        today_excess_pct=3.5,
        cal=cal,
    )
    assert stats["consecutive_days"] == 2  # 2026-12-24 + 2026-12-25 ONLY (NOT 3!)
    assert stats["prev_rank"] == 2
    assert stats["rank_drop"] == -1

    # THS hot list empty must not block Eastmoney BK evaluation
    ev = evaluate_boards(
        rankings={"concept": [{"board_code": "BK0917", "board_name": "半导体", "rank": 1, "pct_chg": 4.0, "turnover_yuan": 2e10}], "industry": []},
        drilled_constituents={"BK0917": [{"code": "600100"}, {"code": "600101"}, {"code": "600102"}]},
        drilled_klines={"BK0917": [{"date": f"2026-12-{d:02d}", "amount_yuan": 1e10} for d in (17, 18, 21, 22, 23, 24)]},
        ths_hot_boards=[],
        zt_codes=["600100", "600101"],
        benchmark_pct_chg=0.5,
        history_rows=rows,
        target_trade_date="2026-12-25",
        is_closed=True,
        cal=cal,
    )
    assert len(ev["attack_boards"]) == 1
    assert ev["attack_boards"][0]["stage"] == STAGE_STRENGTHENING
    assert ev["attack_boards"][0]["ths_hot_hit"] is False


def test_stage1_watchlist_decoupled_negative_pullback_and_stage2_failure_escalation() -> None:
    account_cfg = load_account_config()
    settings = load_settings()

    attack_boards = [{"board_code": "BK0917", "board_name": "半导体", "stage": STAGE_STRENGTHENING, "strength_score": 88.0}]
    constituents = {
        "BK0917": [
            # Negative pullback Main-Board stock (must stay positive pre_rank_score, not flip sign)
            {"code": "600100", "name": "龙头A", "price": 20.0, "pct_chg": -1.5, "amount_yuan": 5e8, "turnover_rate_pct": 5.0, "prev_close": 20.30, "list_date": "2018-01-01", "main_net_inflow_yuan": 3e7, "suspended": False},
            # ChiNext 300xxx must be excluded
            {"code": "300750", "name": "创业板股", "price": 20.0, "pct_chg": 15.0, "amount_yuan": 9e8, "turnover_rate_pct": 8.0, "prev_close": 17.4, "list_date": "2018-01-01", "main_net_inflow_yuan": 5e7, "suspended": False},
            # Too expensive for total_equity=5000 (price 60 -> 6000 > 5000) -> excluded
            {"code": "600519", "name": "高价股", "price": 60.0, "pct_chg": 4.0, "amount_yuan": 8e8, "turnover_rate_pct": 4.0, "prev_close": 57.7, "list_date": "2018-01-01", "main_net_inflow_yuan": 2e7, "suspended": False},
        ]
    }
    s1 = stage1_filter_candidates(
        attack_boards=attack_boards,
        constituents_by_board=constituents,
        total_equity=5000.0,
        account_cfg=account_cfg,
        filters_cfg=settings["filters"],
        is_closed=True,
    )
    assert [c["code"] for c in s1] == ["600100"]
    assert s1[0]["pre_rank_score"] > 0
    # ChiNext excluded from Main-Board intra-board rank -> 600100 is rank 2 behind 600519 (not behind 300750)
    assert s1[0]["board_main_rank"] == 2

    # Stage 2 >20% K-line failure rate escalates to Fatal RuntimeError
    with pytest.raises(RuntimeError, match="失败率过高"):
        stage2_screen_and_rank(
            stage1_candidates=s1,
            klines_by_code={},
            kline_failed_codes=["600100"],
            risk_results={"600100": {"passed": True, "reasons": []}},
            target_trade_date="2026-12-25",
            filters_cfg=settings["filters"],
        )

    # Exact 5-dim edge cases: 9pt near-pattern & LHB [-0.2, 0] bridge
    s5_mid = score_stock_5dim(
        close=10.2,
        ma5=10.0,
        ma10=9.8,
        ma20=9.5,
        high10_close=10.35,  # 10.2 >= 10.35*0.98 = 10.143 -> near breakout (9pt)
        vol_ratio_5d=1.05,
        est_turnover_rate_pct=8.0,
        amount_yuan=2e8,
        main_net_inflow_yuan=None,
        board_main_rank=1,
        lhb_net_buy_yi=-0.1,  # [-0.2, 0] -> 5*(1 - 0.5) = 2.5
    )
    assert s5_mid["components"]["trend_vol_30"] == 21.0  # 12 + 9
    assert s5_mid["components"]["fundflow_20"] == 10.0
    assert s5_mid["components"]["lhb_10"] == 2.5


@pytest.mark.parametrize("capital", [2000.0, 5000.0, 10000.0, 50000.0, 100000.0])
def test_dynamic_custom_capital_sizing_across_tiers(capital: float) -> None:
    account_cfg = load_account_config()
    fees_cfg = account_cfg["fees"]

    # Exact A_min = 2875 eliminates the 1-cent rounding mismatch at 2874
    a_min = calc_min_economic_amount(fees_cfg)
    assert a_min == 2875
    assert roundtrip_fee_pct(2874.0, fees_cfg) > fees_cfg["max_roundtrip_fee_pct"]
    assert roundtrip_fee_pct(2875.0, fees_cfg) <= fees_cfg["max_roundtrip_fee_pct"]

    res = calc_single_order_size(
        11.20,
        remaining_cash=capital,
        remaining_slots=2,
        total_equity=capital,
        account_cfg=account_cfg,
    )
    if capital < a_min:
        # 2000 RMB (< A_min): never deadlocks, allows 100 shares with high-fee reminder
        assert res["eligible"] is True
        assert res["shares"] == 100
        assert res["high_fee_warning"] is True
    elif capital == 5000.0:
        # Revised Option A: 2-slot normal hard single cap = 65% (3250 RMB); @11.20 2 lots=2240<2875 & 3 lots=3360>3250 -> rejected rather than breaching 65%!
        assert res["eligible"] is False
        # Whereas @10.00 (3 lots = 3000 <= 3250 and >= 2875) OR 1-slot mode passes cleanly!
        res_10 = calc_single_order_size(10.00, remaining_cash=capital, remaining_slots=2, total_equity=capital, account_cfg=account_cfg)
        assert res_10["eligible"] is True and res_10["shares"] == 300 and res_10["consolidated"] is True
        res_1slot = calc_single_order_size(11.20, remaining_cash=capital, remaining_slots=1, total_equity=capital, account_cfg=account_cfg)
        assert res_1slot["eligible"] is True and res_1slot["shares"] == 400
    else:
        # >= 10000 RMB splits cleanly into 2 slots without needing consolidation
        assert res["eligible"] is True
        assert res["shares"] >= 100
        assert res["shares"] % 100 == 0
        assert res["cash_needed"] <= capital + 1e-6
        assert res["consolidated"] is False
        assert res["high_fee_warning"] is False


def test_sizing_penny_boundary_fragment_rejection_and_no_overcommitment() -> None:
    account_cfg = load_account_config()

    # Exact 1-lot penny boundary for 5000 RMB with 0.1% slippage + 5 RMB min comm + 0.001% transfer:
    # price=49.89 -> p_buf=49.94 -> gross=4994 -> buy_fee=5.05 -> 4999.05 <= 5000 (PASS)
    # price=49.90 -> p_buf=49.95 -> gross=4995 -> buy_fee=5.05 -> 5000.05 > 5000 (FAIL)
    ok_lot = calc_single_order_size(49.89, remaining_cash=5000.0, remaining_slots=1, total_equity=5000.0, account_cfg=account_cfg)
    fail_lot = calc_single_order_size(49.90, remaining_cash=5000.0, remaining_slots=1, total_equity=5000.0, account_cfg=account_cfg)
    assert ok_lot["eligible"] is True and ok_lot["shares"] == 100
    assert fail_lot["eligible"] is False

    # Fragment cash rejection: total_equity=10000 (>= A_min), but only 2000 cash left after holding 1 position
    frag = calc_single_order_size(15.00, remaining_cash=2000.0, remaining_slots=1, total_equity=10000.0, account_cfg=account_cfg)
    assert frag["eligible"] is False
    assert "碎片仓" in frag["reason"]

    # Sequential greedy prevents over-commitment across 2 candidates when 1st triggers consolidation
    settings = load_settings()
    cands = [
        {"code": "600100", "name": "股A", "board_code": "BK1", "board_name": "半导体", "board_stage": STAGE_STRENGTHENING, "board_main_rank": 1, "price": 55.0, "prev_close": 53.0, "ma5": 54.0, "score": 85.0, "ma_tag": "均线多头", "pattern_tag": "放量突破", "est_turnover_rate_pct": 8.0, "vol_ratio_5d": 1.5, "main_net_inflow_yuan": 5e7},
        {"code": "600200", "name": "股B", "board_code": "BK2", "board_name": "稀土", "board_stage": STAGE_STARTING, "board_main_rank": 1, "price": 58.0, "prev_close": 56.0, "ma5": 57.0, "score": 82.0, "ma_tag": "均线多头", "pattern_tag": "放量突破", "est_turnover_rate_pct": 7.0, "vol_ratio_5d": 1.4, "main_net_inflow_yuan": 4e7},
    ]
    acct_state = {"cash": 10000.0, "total_shares_units": 10000.0, "peak_unit_nav": 1.0, "buy_paused": False, "positions": []}
    sig = generate_close_decision_signals(
        slot="close_decision",
        target_trade_date="2026-12-25",
        now_time_bj="14:30:00",
        sentiment={"score": 68.0},
        candidates=cands,
        board_lookup={},
        account_state=acct_state,
        live_position_quotes={},
        account_cfg=account_cfg,
        settings_cfg=settings,
    )
    # 股A consolidates on 10000 cash (100 shares ~ 5511元); remaining ~4489 cannot afford 股B (5800) -> only 1 BUY, never over-commits!
    assert len(sig["buy_signals"]) == 1
    assert sig["buy_signals"][0]["code"] == "600100"
    assert len(sig["watchlist"]) == 1


def test_stop_loss_clamp_live_drawdown_dual_cutoffs_and_midday_block() -> None:
    account_cfg = load_account_config()
    settings = load_settings()

    # Even if ma5 > ref_price (pullback slightly below ma5), stop_loss MUST be strictly < ref_price ([-6%, -3%])
    lv = calc_trade_levels(ref_price=10.00, prev_close=10.00, code="600100", ma5=10.50, strategy_cfg=settings["strategy"])
    assert lv["stop_loss"] == 9.70
    assert lv["stop_loss"] < 10.00
    assert lv["take_profit"] == 0.0
    assert lv["breakeven_trigger_price"] == 10.60

    # Deep below ma5 clamps at -6%
    lv2 = calc_trade_levels(ref_price=10.00, prev_close=10.00, code="600100", ma5=8.50, strategy_cfg=settings["strategy"])
    assert lv2["stop_loss"] == 9.40

    pos = {
        "code": "600100",
        "name": "持仓股",
        "board_code": "BK1",
        "board_name": "半导体",
        "shares": 100,
        "sellable_shares": 100,
        "avg_cost": 100.0,
        "buy_date": "2026-12-24",
        "last_close": 100.0,
        "stop_loss": 95.0,
        "take_profit": 108.0,
    }
    cand = {
        "code": "600200",
        "name": "新股B",
        "board_code": "BK2",
        "board_name": "稀土",
        "board_stage": STAGE_STARTING,
        "board_main_rank": 1,
        "price": 20.0,
        "prev_close": 19.5,
        "ma5": 19.8,
        "score": 85.0,
        "ma_tag": "均线多头",
        "pattern_tag": "放量突破",
        "est_turnover_rate_pct": 8.0,
        "vol_ratio_5d": 1.5,
        "main_net_inflow_yuan": 4e7,
    }

    # 1. Non-trading slots (e.g. premarket) must NEVER emit BUY/SELL orders
    pre = generate_close_decision_signals(
        slot="premarket",
        target_trade_date="2026-12-25",
        now_time_bj="08:30:00",
        sentiment={"score": 68.0},
        candidates=[cand],
        board_lookup={"BK1": {"board_name": "半导体", "stage": STAGE_RETREAT, "in_top20": True, "excess_pct": -1.0}},
        account_state={"cash": 10000.0, "total_shares_units": 20000.0, "peak_unit_nav": 1.0, "buy_paused": False, "positions": [pos]},
        live_position_quotes={"600100": {"price": 94.0, "low": 93.0, "high": 99.0, "suspended": False}},
        account_cfg=account_cfg,
        settings_cfg=settings,
    )
    assert pre["buy_signals"] == []
    assert pre["sell_signals"] == []

    # 2. At 14:48 (>14:45 BUY cutoff, <=14:54 SELL cutoff): BUY blocked, SELL STILL ALLOWED, intraday trigger synced!
    res_cutoff = generate_close_decision_signals(
        slot="close_decision",
        target_trade_date="2026-12-25",
        now_time_bj="14:48:00",
        sentiment={"score": 68.0},
        candidates=[cand],
        board_lookup={"BK1": {"board_name": "半导体", "stage": STAGE_RETREAT, "in_top20": True, "excess_pct": -1.0}},
        account_state={"cash": 10000.0, "total_shares_units": 20000.0, "peak_unit_nav": 1.0, "buy_paused": False, "positions": [pos]},
        live_position_quotes={"600100": {"price": 94.0, "low": 93.5, "high": 99.0, "suspended": False}},
        account_cfg=account_cfg,
        settings_cfg=settings,
    )
    assert res_cutoff["buy_cutoff_hit"] is True
    assert res_cutoff["sell_cutoff_hit"] is False
    assert res_cutoff["buy_signals"] == []
    assert len(res_cutoff["sell_signals"]) == 1
    assert len(res_cutoff["intraday_triggered"]) == 1

    # 3. 14:30 real-time drawdown > 15% pauses new BUY on the spot
    res_dd = generate_close_decision_signals(
        slot="close_decision",
        target_trade_date="2026-12-25",
        now_time_bj="14:30:00",
        sentiment={"score": 68.0},
        candidates=[cand],
        board_lookup={},
        account_state={"cash": 8000.0, "total_shares_units": 20000.0, "peak_unit_nav": 1.0, "buy_paused": False, "positions": [pos]},
        live_position_quotes={"600100": {"price": 80.0, "low": 80.0, "high": 90.0, "suspended": False}},  # equity=16000 -> nav=0.80 -> dd=20% > 15%
        account_cfg=account_cfg,
        settings_cfg=settings,
    )
    assert res_dd["live_buy_paused"] is True
    assert res_dd["buy_signals"] == []


def test_verification_dual_gate_trimming_6_slots_and_no_ai_cliches(tmp_path: Path) -> None:
    # Sparse snapshots: 200 natural-day span but only 50 snapshot days -> MUST remain 【未验证】
    snap_dir = tmp_path / "snapshots"
    start = date(2026, 1, 5)
    for i in range(50):
        d = (start + timedelta(days=i * 4)).isoformat()
        p = snap_dir / d / "afterhours.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"status": "ok", "target_trade_date": d, "data_time": f"{d} 20:30:00"}), encoding="utf-8")
    v_sparse = check_verification_status(snap_dir, "2026-08-01")
    assert v_sparse["verified"] is False
    assert v_sparse["tag"] == "【未验证】"

    # Populate up to 125 distinct snapshot days across >=180 natural days -> verified!
    for i in range(125):
        d = (start + timedelta(days=i * 2)).isoformat()
        p = snap_dir / d / "close_decision.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"status": "ok", "target_trade_date": d, "data_time": f"{d} 14:30:00"}), encoding="utf-8")
    v_full = check_verification_status(snap_dir, "2026-12-25")
    assert v_full["verified"] is True
    assert v_full["tag"] == ""

    # 1200-char priority trimming NEVER truncates protected header/sell/buy 6 elements
    protected = [
        "结论：尾盘买1只【未验证】",
        "【尾盘买入建议（6要素条件单）】\n1. 测试股(600100) 止损价：9.50 止盈价：10.80 放弃条件：突破上限放弃",
    ]
    huge_trimmable = [
        {"key": "watchlist", "priority": 1, "header": "【观察股】", "lines": [f"- 观察{i} " + "长文案" * 30 for i in range(6)], "compact": "【观察股】简版"},
        {"key": "news", "priority": 2, "header": "【快讯】", "lines": [f"- 快讯{i} " + "新闻" * 30 for i in range(6)], "compact": "【快讯】简版"},
        {"key": "etf", "priority": 3, "header": "【ETF】", "lines": [f"- ETF{i} " + "数据" * 20 for i in range(4)], "compact": "【ETF】简版"},
        {"key": "boards", "priority": 4, "header": "【板块】", "lines": [f"- 板块{i} " + "强势" * 20 for i in range(4)], "compact": "【板块】简版"},
    ]
    trimmed = trim_sections_to_budget(protected, huge_trimmable, max_chars=400)
    assert len(trimmed) <= 400
    assert "止损价：9.50 止盈价：10.80 放弃条件：突破上限放弃" in trimmed
    assert "【观察股】" not in trimmed  # lowest priority dropped first

    # All 6 slots render cleanly, respect titles, and contain ZERO AI clichés
    base_payload = {
        "data_time": "2026-12-25 14:30:00",
        "run_time_bj": "2026-12-25 09:31:00",
        "target_trade_date": "2026-12-28",
        "unverified_tag": "【未验证】",
        "indices": {"000001": {"pct_chg": 0.35}},
        "sentiment": {"score": 68.0, "label": "赚钱效应强", "metrics": {"up_count": 3500, "down_count": 1400, "zt_count": 72, "dt_count": 3, "zb_count": 12, "max_lbc": 5, "est_full_day_turnover_yi": 13500, "sh_sz_turnover_yi": 13500, "vol_ratio_20d": 1.15}},
        "account_snapshot": {"unit_nav": 1.012, "current_drawdown_pct": 0.01, "cash": 10000.0, "positions": [], "buy_paused": False},
        "benchmark_name": "上证",
        "excess_return_pct": 0.80,
        "signals": {
            "buy_signals": [{"code": "600100", "name": "龙头A", "board_name": "半导体", "score": 84.0, "shares": 400, "ref_price": 11.2, "max_buy_price": 11.37, "stop_loss": 10.64, "take_profit": 12.10, "abandon_rule": "14:50前超上限放弃", "reason": "半导体走强"}],
            "sell_signals": [{"code": "600200", "name": "旧股B", "action_label": "止盈", "shares": 200, "ref_price": 15.0, "reason": "达到止盈价"}],
            "intraday_triggered": [],
            "watchlist": [],
            "buy_blocked_reasons": [],
            "buy_cutoff_hit": False,
        },
        "top_news": [{"title": "央行开展逆回购操作维护流动性合理充裕", "time_bj": "2026-12-25 09:00:00", "is_major": True}],
        "etf_panel": {"ok": True, "items": [{"code": "588170", "name": "科创半导体ETF", "price": 1.25, "pct_chg": 2.1, "amount_yi": 8.5}]},
        "drilled_boards": [{"board_name": "半导体", "stage": STAGE_STRENGTHENING, "pct_chg": 3.5, "excess_pct": 3.1, "limit_up_count": 4, "turnover_ratio_5d": 1.5, "consecutive_days": 2, "strength_score": 85.0}],
        "retreat_boards": [],
    }
    sub_cd, body_cd = render_slot_report("close_decision", base_payload)
    assert sub_cd == "14:30 卖1买1｜大盘情绪68"
    assert len(body_cd) <= 1200

    sub_auc_delay, _ = render_slot_report("auction", dict(base_payload, delayed=True))
    assert "开盘初段快报(竞价延迟)" in sub_auc_delay

    for sl in ("premarket", "auction", "midday", "close_decision", "afterhours", "weekend"):
        s, b = render_slot_report(sl, base_payload)
        assert s and len(b) <= 1200
        assert_no_ai_cliches(s + "\n" + b)

    with pytest.raises(ValueError, match="禁用AI腔"):
        assert_no_ai_cliches(f"今日市场波动，{BANNED_AI_PHRASES[0]}，建议观望。")


def test_stage1_capital_agnostic_and_prepare_public_candidates_top15() -> None:
    from ashare.engine.screener import prepare_public_candidates

    account_cfg = load_account_config()
    settings = load_settings()

    attack_boards = [
        {"board_code": "BK0888", "board_name": "半导体设备", "stage": STAGE_STRENGTHENING, "strength_score": 88.0},
    ]
    constituents = {
        "BK0888": [
            {
                "code": "600519",
                "name": "高价白马",
                "price": 1500.0,
                "prev_close": 1460.0,
                "pct_chg": 2.74,
                "amount_yuan": 2.5e9,
                "turnover_rate_pct": 2.5,
                "list_date": "2001-08-27",
                "main_net_inflow_yuan": 1.2e8,
                "suspended": False,
            },
            {
                "code": "600501",
                "name": "中价龙头",
                "price": 12.0,
                "prev_close": 11.5,
                "pct_chg": 4.35,
                "amount_yuan": 4.0e8,
                "turnover_rate_pct": 6.0,
                "list_date": "2018-01-10",
                "main_net_inflow_yuan": 4.0e7,
                "suspended": False,
            },
        ]
    }
    # Capital-agnostic Stage 1 (total_equity=None) MUST retain the 1500 RMB stock!
    s1 = stage1_filter_candidates(
        attack_boards=attack_boards,
        constituents_by_board=constituents,
        total_equity=None,
        account_cfg=account_cfg,
        filters_cfg=settings["filters"],
        quote_time_bj="14:30:00",
        is_closed=False,
        top_n=20,
    )
    assert {c["code"] for c in s1} == {"600519", "600501"}

    # prepare_public_candidates enriches up to Top 15 with levels, reason & public rule flags
    scored_18 = [
        {
            "code": f"600{100 + i:03d}",
            "name": f"测试主板{i}",
            "board_code": f"BK{i % 3}",
            "board_name": f"板块{i % 3}",
            "board_stage": STAGE_STRENGTHENING,
            "board_main_rank": 1,
            "price": 10.0 + i,
            "prev_close": 9.8 + i,
            "pct_chg": 2.0,
            "ma5": 9.9 + i,
            "ma10": 9.6 + i,
            "ma20": 9.3 + i,
            "est_turnover_yuan": 3.0e8,
            "est_turnover_rate_pct": 6.0,
            "vol_ratio_5d": 1.4,
            "score": 90.0 - i * 1.5,
            "ma_tag": "均线多头",
            "pattern_tag": "放量突破",
            "main_net_inflow_yuan": 3.0e7,
            "lhb_net_buy_yi": 0.2,
        }
        for i in range(18)
    ]
    pub = prepare_public_candidates(
        scored_candidates=scored_18,
        strategy_cfg=settings["strategy"],
        target_trade_date="2026-12-25",
        limit=15,
    )
    assert len(pub) == 15
    assert pub[0]["code"] == "600100"
    assert pub[0]["stop_loss"] < pub[0]["ref_price"] < pub[0]["breakeven_trigger_price"]
    assert pub[0]["take_profit"] == 0.0
    assert pub[0]["max_buy_price"] > pub[0]["ref_price"]
    assert pub[0]["abandon_rule"] and pub[0]["reason"]
    assert pub[0]["qualifies_public_rules"] is True
    # Lower-scoring candidate below 72 is flagged as not qualifying
    low_cands = [c for c in pub if c["score"] < 72.0]
    assert low_cands and all(not c["qualifies_public_rules"] for c in low_cands)


def test_midday_4_market_gates_strict_enforcement() -> None:
    from ashare.engine.screener import evaluate_midday_market_gates

    settings = load_settings()
    scfg = settings["strategy"]

    # 1. Strong healthy morning -> PASS
    ok_res = evaluate_midday_market_gates(
        {"applicable": True, "score": 64.0, "metrics": {"zb_rate_pct": 22.0, "vol_ratio_20d": 1.15}},
        scfg,
    )
    assert ok_res["market_ok"] is True
    assert ok_res["blocked_reasons"] == []

    # 2. Sentiment 52 (would pass 14:30 [45,82], MUST fail midday [58,82])
    low_sent = evaluate_midday_market_gates(
        {"applicable": True, "score": 52.0, "metrics": {"zb_rate_pct": 20.0, "vol_ratio_20d": 1.10}},
        scfg,
    )
    assert low_sent["market_ok"] is False
    assert low_sent["sentiment_ok"] is False

    # 3. High broken-limit rate > 35% -> BLOCK
    high_zb = evaluate_midday_market_gates(
        {"applicable": True, "score": 68.0, "metrics": {"zb_rate_pct": 41.2, "vol_ratio_20d": 1.20}},
        scfg,
    )
    assert high_zb["market_ok"] is False
    assert high_zb["zb_rate_ok"] is False

    # 4. Missing zb_rate_pct requires elevated sentiment >= 65
    no_zb_low = evaluate_midday_market_gates(
        {"applicable": True, "score": 62.0, "metrics": {"zb_rate_pct": None, "vol_ratio_20d": 1.10}},
        scfg,
    )
    assert no_zb_low["market_ok"] is False
    no_zb_high = evaluate_midday_market_gates(
        {"applicable": True, "score": 66.0, "metrics": {"zb_rate_pct": None, "vol_ratio_20d": 1.10}},
        scfg,
    )
    assert no_zb_high["market_ok"] is True

    # 5. Low volume ratio < 0.90 -> BLOCK
    low_vol = evaluate_midday_market_gates(
        {"applicable": True, "score": 70.0, "metrics": {"zb_rate_pct": 18.0, "vol_ratio_20d": 0.82}},
        scfg,
    )
    assert low_vol["market_ok"] is False
    assert low_vol["vol_ratio_ok"] is False


def test_midday_microstructure_and_6dim_scoring() -> None:
    from ashare.engine.screener import (
        compute_intraday_microstructure,
        prepare_public_candidates,
        score_stock_midday_6dim,
    )

    settings = load_settings()

    # Healthy strong morning: open 10.10, low 10.05, high 10.55, price 10.50, prev_close 10.00, vwap 10.35
    q_good = {
        "open": 10.10,
        "high": 10.55,
        "low": 10.05,
        "price": 10.50,
        "prev_close": 10.00,
        "volume_lots": 100000.0,
        "amount_yuan": 103500000.0,  # exact vwap 10.35
    }
    ms_good = compute_intraday_microstructure(q_good)
    assert ms_good["vwap"] == 10.35
    assert ms_good["vwap_dev"] == pytest.approx((10.50 - 10.35) / 10.35, abs=1e-4)
    assert ms_good["pullback_from_high"] == pytest.approx(0.005, abs=1e-4)
    assert ms_good["close_loc"] == pytest.approx(0.90, abs=1e-4)
    assert ms_good["open_pct"] == pytest.approx(0.01, abs=1e-4)

    s_good = score_stock_midday_6dim(
        close=10.50,
        ma5=10.20,
        ma10=10.00,
        ma20=9.80,
        high10_close=10.40,
        vol_ratio_5d=1.6,
        est_turnover_rate_pct=9.0,
        amount_yuan=1.035e8,
        main_net_inflow_yuan=6.5e6,
        board_main_rank=1,
        lhb_net_buy_yi=0.5,
        microstructure=ms_good,
    )
    assert s_good["score"] == 100.0
    assert s_good["components"]["micro_25"] == 25.0

    # Long upper shadow trap: high 10.80 -> price 10.30 (5% pullback, below vwap 10.55)
    q_trap = {
        "open": 10.50,  # +5% high open -> fake red/green drop
        "high": 10.80,
        "low": 10.20,
        "price": 10.30,
        "prev_close": 10.00,
        "volume_lots": 100000.0,
        "amount_yuan": 105500000.0,
    }
    ms_trap = compute_intraday_microstructure(q_trap)
    assert ms_trap["pullback_from_high"] == pytest.approx(0.05, abs=1e-4)
    assert ms_trap["vwap_dev"] < -0.02

    # prepare_public_candidates(slot="midday") enforces score >= 76 and microstructure vetoes
    pub = prepare_public_candidates(
        scored_candidates=[
            {
                "code": "600501",
                "name": "午盘强龙",
                "board_code": "BK1",
                "board_name": "半导体",
                "board_stage": STAGE_STRENGTHENING,
                "board_main_rank": 1,
                "price": 10.50,
                "prev_close": 10.00,
                "pct_chg": 5.0,
                "ma5": 10.20,
                "ma10": 10.00,
                "ma20": 9.80,
                "est_turnover_yuan": 3.0e8,
                "est_turnover_rate_pct": 9.0,
                "vol_ratio_5d": 1.6,
                "score": 88.0,
                "score_components": s_good["components"],
                "ma_tag": "均线多头",
                "pattern_tag": "放量突破",
                "micro_tag": "站稳均价线/光头承接",
                "microstructure": ms_good,
                "main_net_inflow_yuan": 3.0e7,
                "lhb_net_buy_yi": 0.2,
            },
            {
                "code": "600502",
                "name": "长上影诱多",
                "board_code": "BK1",
                "board_name": "半导体",
                "board_stage": STAGE_STRENGTHENING,
                "board_main_rank": 2,
                "price": 10.30,
                "prev_close": 10.00,
                "pct_chg": 3.0,
                "ma5": 10.10,
                "ma10": 9.90,
                "ma20": 9.70,
                "est_turnover_yuan": 3.0e8,
                "est_turnover_rate_pct": 9.0,
                "vol_ratio_5d": 1.6,
                "score": 78.0,
                "score_components": {},
                "ma_tag": "均线多头",
                "pattern_tag": "放量突破",
                "micro_tag": "破均价线/长上影回落",
                "microstructure": ms_trap,
                "main_net_inflow_yuan": 3.0e7,
                "lhb_net_buy_yi": 0.0,
            },
            {
                "code": "600503",
                "name": "低分不足76",
                "board_code": "BK2",
                "board_name": "电力",
                "board_stage": STAGE_STRENGTHENING,
                "board_main_rank": 1,
                "price": 10.50,
                "prev_close": 10.00,
                "pct_chg": 5.0,
                "ma5": 10.20,
                "ma10": 10.00,
                "ma20": 9.80,
                "est_turnover_yuan": 3.0e8,
                "est_turnover_rate_pct": 9.0,
                "vol_ratio_5d": 1.6,
                "score": 74.5,  # passes 72 close_decision, MUST fail 76 midday!
                "score_components": {},
                "ma_tag": "均线多头",
                "pattern_tag": "放量突破",
                "microstructure": ms_good,
                "main_net_inflow_yuan": 1.0e7,
                "lhb_net_buy_yi": None,
            },
        ],
        strategy_cfg=settings["strategy"],
        target_trade_date="2026-12-25",
        slot="midday",
        limit=15,
    )
    by_code = {c["code"]: c for c in pub}
    assert by_code["600501"]["qualifies_public_rules"] is True
    assert "13:00" in by_code["600501"]["abandon_rule"]
    assert by_code["600502"]["qualifies_public_rules"] is False
    assert any("均价" in r or "上影" in r or "回落" in r for r in by_code["600502"]["rule_block_reasons"])
    assert by_code["600503"]["qualifies_public_rules"] is False
    assert any("76" in r for r in by_code["600503"]["rule_block_reasons"])


def test_midday_sell_anti_washout_protection_and_full_position_buy() -> None:
    account_cfg = load_account_config()
    settings = load_settings()

    pos_strong = {
        "code": "600101",
        "name": "逆势扛住老仓",
        "board_code": "BK1",
        "board_name": "半导体",
        "shares": 100,
        "sellable_shares": 100,
        "avg_cost": 10.0,
        "buy_date": "2026-12-24",
        "last_close": 10.0,
        "stop_loss": 9.40,
        "take_profit": 10.80,
    }
    pos_weak = {
        "code": "600102",
        "name": "随板块走弱老仓",
        "board_code": "BK1",
        "board_name": "半导体",
        "shares": 100,
        "sellable_shares": 100,
        "avg_cost": 10.0,
        "buy_date": "2026-12-24",
        "last_close": 10.0,
        "stop_loss": 9.40,
        "take_profit": 10.80,
    }
    board_lookup = {"BK1": {"board_name": "半导体", "stage": STAGE_RETREAT, "in_top20": True, "excess_pct": -1.2}}
    # 600101 is green + above VWAP -> anti-washout MUST keep it at midday!
    # 600102 is red & below VWAP -> MUST trigger midday retreat sell!
    live_quotes = {
        "600101": {"price": 10.25, "open": 10.05, "high": 10.30, "low": 10.00, "prev_close": 10.00, "pct_chg": 2.5, "volume_lots": 10000.0, "amount_yuan": 10150000.0, "suspended": False},
        "600102": {"price": 9.85, "open": 10.00, "high": 10.05, "low": 9.80, "prev_close": 10.00, "pct_chg": -1.5, "volume_lots": 10000.0, "amount_yuan": 9950000.0, "suspended": False},
    }
    res_sell = generate_close_decision_signals(
        slot="midday",
        target_trade_date="2026-12-25",
        now_time_bj="11:35:00",
        sentiment={"applicable": True, "score": 66.0, "metrics": {"zb_rate_pct": 20.0, "vol_ratio_20d": 1.15}},
        candidates=[],
        board_lookup=board_lookup,
        account_state={"cash": 5000.0, "total_shares_units": 7000.0, "peak_unit_nav": 1.0, "buy_paused": False, "positions": [pos_strong, pos_weak]},
        live_position_quotes=live_quotes,
        account_cfg=account_cfg,
        settings_cfg=settings,
    )
    assert [s["code"] for s in res_sell["sell_signals"]] == ["600102"]

    # Empty account + 2 qualifying distinct-board midday stocks -> full-position buys BOTH (2 slots)
    good_ms = {"vwap": 10.30, "vwap_dev": 0.015, "pullback_from_high": 0.005, "close_loc": 0.90, "open_pct": 0.01, "open_ratio": 1.03}
    cands_2 = [
        {
            "code": "600301", "name": "午盘龙头A", "board_code": "BK2", "board_name": "电力",
            "board_stage": STAGE_STARTING, "board_main_rank": 1, "price": 10.45, "prev_close": 10.0, "pct_chg": 4.5,
            "ma5": 10.10, "score": 86.0, "ma_tag": "均线多头", "pattern_tag": "放量突破",
            "est_turnover_rate_pct": 8.0, "vol_ratio_5d": 1.5, "main_net_inflow_yuan": 3e7, "microstructure": good_ms,
        },
        {
            "code": "600302", "name": "午盘龙头B", "board_code": "BK3", "board_name": "化工",
            "board_stage": STAGE_STRENGTHENING, "board_main_rank": 1, "price": 10.40, "prev_close": 10.0, "pct_chg": 4.0,
            "ma5": 10.05, "score": 82.0, "ma_tag": "均线多头", "pattern_tag": "放量突破",
            "est_turnover_rate_pct": 7.5, "vol_ratio_5d": 1.4, "main_net_inflow_yuan": 2e7, "microstructure": good_ms,
        },
    ]
    res_buy = generate_close_decision_signals(
        slot="midday",
        target_trade_date="2026-12-25",
        now_time_bj="11:35:00",
        sentiment={"applicable": True, "score": 66.0, "metrics": {"zb_rate_pct": 20.0, "vol_ratio_20d": 1.15}},
        candidates=cands_2,
        board_lookup={},
        account_state={"cash": 20000.0, "total_shares_units": 20000.0, "peak_unit_nav": 1.0, "buy_paused": False, "positions": []},
        live_position_quotes={},
        account_cfg=account_cfg,
        settings_cfg=settings,
    )
    assert [b["code"] for b in res_buy["buy_signals"]] == ["600301", "600302"]

    # After 12:55 buy cutoff -> midday BUY blocked!
    res_late = generate_close_decision_signals(
        slot="midday",
        target_trade_date="2026-12-25",
        now_time_bj="12:56:00",
        sentiment={"applicable": True, "score": 66.0, "metrics": {"zb_rate_pct": 20.0, "vol_ratio_20d": 1.15}},
        candidates=cands_2,
        board_lookup={},
        account_state={"cash": 20000.0, "total_shares_units": 20000.0, "peak_unit_nav": 1.0, "buy_paused": False, "positions": []},
        live_position_quotes={},
        account_cfg=account_cfg,
        settings_cfg=settings,
    )
    assert res_late["buy_cutoff_hit"] is True
    assert res_late["buy_signals"] == []


def test_updated_strategy_and_risk_config() -> None:
    settings = load_settings()
    acct = load_account_config()
    strat = settings["strategy"]
    site = settings["site"]
    risk = acct["risk"]

    assert strat["market_regime_indices"] == ["000001", "000300", "399006", "000688"]
    assert strat["market_regime_ma_window"] == 20
    assert strat["market_regime_attack_min_above"] == 2
    assert strat["stop_loss_min_pct"] == 0.03
    assert strat["stop_loss_max_pct"] == 0.06
    assert strat["take_profit_mode"] == "trailing"
    assert strat["take_profit_pct"] == 0.0
    assert strat["breakeven_trigger_pct"] == 0.06
    assert strat["breakeven_buffer_pct"] == 0.002
    assert strat["trailing_tier1_trigger_pct"] == 0.10
    assert strat["trailing_tier1_drawdown_pct"] == 0.07
    assert strat["trailing_tier1_min_lock_pct"] == 0.02
    assert strat["trailing_tier2_trigger_pct"] == 0.20
    assert strat["trailing_tier2_drawdown_pct"] == 0.06
    assert strat["ma10_exit_enabled"] is True
    assert strat["max_hold_trading_days"] == 0

    assert site["tracked_quotes_lookback_days"] == 60

    assert risk["elastic_single_lot_max_equity_pct"] == 0.65
    assert risk["caution_drawdown_pct"] == 0.08
    assert risk["max_drawdown_pause_pct"] == 0.15
    assert risk["cooldown_trading_days"] == 10
    assert risk["resume_min_sentiment"] == 50.0
    assert risk["resume_require_attack_regime"] is True


def test_market_regime_4_indices_and_effective_max_positions() -> None:
    from ashare.engine.screener import compute_market_regime, resolve_effective_max_positions

    prior_19 = [100.0] * 19
    # 2/4 strictly above MA20 -> attack (2)
    r_attack = compute_market_regime(
        {
            "000001": {"prior_closes": prior_19, "current_close": 101.0},  # ma20=100.05 -> above
            "000300": {"prior_closes": prior_19, "current_close": 100.0},  # ma20=100.00 -> NOT strictly above
            "399006": {"prior_closes": prior_19, "current_close": 102.0},  # above
            "000688": {"prior_closes": prior_19, "current_close": 98.0},   # below
        }
    )
    assert r_attack["regime"] == "attack"
    assert r_attack["regime_code"] == 2
    assert r_attack["above_count"] == 2
    assert r_attack["total_count"] == 4

    # 1/4 -> caution (1)
    r_caution = compute_market_regime(
        {
            "000001": {"prior_closes": prior_19, "current_close": 101.0},
            "000300": {"prior_closes": prior_19, "current_close": 99.0},
            "399006": {"prior_closes": prior_19, "current_close": 98.0},
            "000688": {"prior_closes": prior_19, "current_close": 97.0},
        }
    )
    assert r_caution["regime"] == "caution"
    assert r_caution["regime_code"] == 1

    # 0/4 -> bear (0)
    r_bear = compute_market_regime(
        {code: {"prior_closes": prior_19, "current_close": 95.0} for code in ("000001", "000300", "399006", "000688")}
    )
    assert r_bear["regime"] == "bear"
    assert r_bear["regime_code"] == 0

    risk_cfg = load_account_config()["risk"]
    # Normal attack (<8% dd) -> base_max (2)
    m_norm = resolve_effective_max_positions(base_max_positions=2, regime="attack", live_cycle_dd=0.05, buy_paused=False, drawdown_mode="cooldown", risk_cfg=risk_cfg)
    assert m_norm["effective_max_positions"] == 2 and m_norm["defensive_single_slot"] is False

    # Attack with dd >= 8% -> defensive single slot (1, Option B full cash allowed)
    m_def = resolve_effective_max_positions(base_max_positions=2, regime="attack", live_cycle_dd=0.08, buy_paused=False, drawdown_mode="cooldown", risk_cfg=risk_cfg)
    assert m_def["effective_max_positions"] == 1 and m_def["defensive_single_slot"] is True

    # Caution / bear / paused / dd > 15% -> 0
    assert resolve_effective_max_positions(base_max_positions=2, regime="caution", live_cycle_dd=0.0, buy_paused=False, risk_cfg=risk_cfg)["effective_max_positions"] == 0
    assert resolve_effective_max_positions(base_max_positions=2, regime="bear", live_cycle_dd=0.0, buy_paused=False, risk_cfg=risk_cfg)["effective_max_positions"] == 0
    assert resolve_effective_max_positions(base_max_positions=2, regime="attack", live_cycle_dd=0.151, buy_paused=False, risk_cfg=risk_cfg)["effective_max_positions"] == 0
    assert resolve_effective_max_positions(base_max_positions=2, regime="attack", live_cycle_dd=0.0, buy_paused=True, risk_cfg=risk_cfg)["effective_max_positions"] == 0

    # drawdown_mode == "off" disables BOTH 8% cap and 15% cap, but STILL respects caution/bear trend gate!
    m_off = resolve_effective_max_positions(base_max_positions=2, regime="attack", live_cycle_dd=0.22, buy_paused=False, drawdown_mode="off", risk_cfg=risk_cfg)
    assert m_off["effective_max_positions"] == 2 and m_off["defensive_single_slot"] is False
    assert resolve_effective_max_positions(base_max_positions=2, regime="caution", live_cycle_dd=0.0, buy_paused=False, drawdown_mode="off", risk_cfg=risk_cfg)["effective_max_positions"] == 0


def test_elastic_2slot_sizing_option_b_and_all_in_consolidation() -> None:
    account_cfg = load_account_config()
    free5_cfg = json.loads(json.dumps(account_cfg))
    free5_cfg["fees"]["commission_min"] = 0.0

    # 18,888 RMB free5, 2 slots, stock @ 105.00 (1 lot ~ 10,516 = 55.7% <= 65%, leftover ~ 8,372 >= a_min):
    # MUST buy 100 shares with consolidated=False so slot #2 stays open!
    s_elastic = calc_single_order_size(105.00, remaining_cash=18888.0, remaining_slots=2, total_equity=18888.0, account_cfg=free5_cfg)
    assert s_elastic["eligible"] is True
    assert s_elastic["shares"] == 100
    assert s_elastic["consolidated"] is False

    # 18,888 RMB free5, 2 slots, stock @ 135.00 (1 lot ~ 13,521 = 71.6% > 65%):
    # Revised Option A CLOSES the old 65%->100% fallback breach in 2-slot mode!
    s_allin = calc_single_order_size(135.00, remaining_cash=18888.0, remaining_slots=2, total_equity=18888.0, account_cfg=free5_cfg)
    assert s_allin["eligible"] is False
    assert s_allin["blocked_code"] == "EXCEEDS_SINGLE_CAP"
    # In explicit 1-slot mode, 100% single stock is permitted
    s_1slot = calc_single_order_size(135.00, remaining_cash=18888.0, remaining_slots=1, total_equity=18888.0, account_cfg=free5_cfg)
    assert s_1slot["eligible"] is True and s_1slot["shares"] == 100

    # 10,000 RMB standard 5-RMB min comm, 2 slots, stock @ 55.00 (1 lot ~ 5,511 = 55.1% <= 65%, leftover ~ 4,489 >= 2,875):
    # MUST keep consolidated=False so slot #2 can buy a 40 RMB stock with remaining 4,489 RMB!
    s_std_elastic = calc_single_order_size(55.00, remaining_cash=10000.0, remaining_slots=2, total_equity=10000.0, account_cfg=account_cfg)
    assert s_std_elastic["eligible"] is True
    assert s_std_elastic["shares"] == 100
    assert s_std_elastic["consolidated"] is False

    # 10,000 RMB standard 5-RMB min comm, 2 slots, stock @ 72.00 (1 lot ~ 7,212 > 65%):
    # Revised Option A rejects 2-slot breach instead of jumping to 72% all-in!
    s_std_allin = calc_single_order_size(72.00, remaining_cash=10000.0, remaining_slots=2, total_equity=10000.0, account_cfg=account_cfg)
    assert s_std_allin["eligible"] is False
    assert s_std_allin["blocked_code"] == "EXCEEDS_SINGLE_CAP"


def test_trailing_stop_ratchet_classification_and_split_peak_scaling() -> None:
    from ashare.backtest.engine import compute_corporate_action_adjustment
    from ashare.engine.screener import classify_stop_exit, update_trailing_stop

    strat = load_settings()["strategy"]
    # +5% gain -> stays initial
    r0 = update_trailing_stop(avg_cost=10.0, peak_price=10.50, current_stop_loss=9.50, current_stage="initial", strategy_cfg=strat)
    assert r0["trailing_stage"] == "initial" and r0["stop_loss"] == 9.50 and r0["ratcheted"] is False

    # +6% gain -> breakeven at avg_cost * 1.002 = 10.02
    r1 = update_trailing_stop(avg_cost=10.0, peak_price=10.60, current_stop_loss=9.50, current_stage="initial", strategy_cfg=strat)
    assert r1["trailing_stage"] == "breakeven" and r1["stop_loss"] == 10.02 and r1["ratcheted"] is True

    # +10% gain -> trailing_1 at max(10.20, 11.00*0.93=10.23) = 10.23
    r2 = update_trailing_stop(avg_cost=10.0, peak_price=11.00, current_stop_loss=r1["stop_loss"], current_stage=r1["trailing_stage"], strategy_cfg=strat)
    assert r2["trailing_stage"] == "trailing_1" and r2["stop_loss"] == 10.23

    # +25% gain -> trailing_2 at 12.50 * 0.94 = 11.75
    r3 = update_trailing_stop(avg_cost=10.0, peak_price=12.50, current_stop_loss=r2["stop_loss"], current_stage=r2["trailing_stage"], strategy_cfg=strat)
    assert r3["trailing_stage"] == "trailing_2" and r3["stop_loss"] == 11.75

    # Monotonic invariant: lower peak input NEVER lowers stop_loss or downgrades stage
    r_mono = update_trailing_stop(avg_cost=10.0, peak_price=10.80, current_stop_loss=11.75, current_stage="trailing_2", strategy_cfg=strat)
    assert r_mono["trailing_stage"] == "trailing_2" and r_mono["stop_loss"] == 11.75 and r_mono["ratcheted"] is False

    # Classification labels
    assert classify_stop_exit("initial", is_gap_open=False)[0] == "stop_loss"
    assert classify_stop_exit("breakeven", is_gap_open=True)[0] == "breakeven_exit"
    assert classify_stop_exit("trailing_1", is_gap_open=False)[0] == "trailing_profit"
    assert classify_stop_exit("trailing_2", is_gap_open=True)[0] == "trailing_profit"

    # 10-for-10 stock split MUST scale peak_price by ex_factor=0.5 alongside stop_loss!
    adj = compute_corporate_action_adjustment(
        shares=200,
        avg_cost=20.0,
        last_close=26.0,
        prev_close=13.0,
        stop_loss=24.44,
        take_profit=0.0,
        peak_price=26.0,
        div_event={"cash_div_per_share": 0.0, "stock_div_per_share": 1.0},
    )
    assert adj is not None
    assert adj["new_shares"] == 400
    assert adj["new_stop_loss"] == 12.22
    assert adj["new_peak_price"] == 13.00


def test_market_regime_deep_bear_ma60_escalation() -> None:
    """KHunter deep-bear gate: 0/4 > MA60 escalates attack threshold from 2/4 to 3/4 > MA20."""
    from ashare.engine.screener import compute_market_regime

    # 40 old days at 120.0 + 19 recent days at 100.0 -> MA60 ≈ 113.3, MA20 ≈ 100.1
    deep_bear_prior = [120.0] * 40 + [100.0] * 19
    # 2/4 above MA20 but 0/4 above MA60 -> MUST downgrade to caution (1, 深熊观望, required_above=3)
    r_downgraded = compute_market_regime(
        {
            "000001": {"prior_closes": deep_bear_prior, "current_close": 102.0},  # >MA20, <MA60
            "000300": {"prior_closes": deep_bear_prior, "current_close": 101.5},  # >MA20, <MA60
            "399006": {"prior_closes": deep_bear_prior, "current_close": 98.0},   # <MA20, <MA60
            "000688": {"prior_closes": deep_bear_prior, "current_close": 97.0},   # <MA20, <MA60
        }
    )
    assert r_downgraded["deep_bear_active"] is True
    assert r_downgraded["above_ma60_count"] == 0
    assert r_downgraded["required_above"] == 3
    assert r_downgraded["regime"] == "caution"
    assert r_downgraded["regime_code"] == 1
    assert r_downgraded["label"] == "深熊观望"

    # 3/4 above MA20 while 0/4 above MA60 -> passes escalated threshold -> attack (2)
    r_breakout = compute_market_regime(
        {
            "000001": {"prior_closes": deep_bear_prior, "current_close": 102.0},
            "000300": {"prior_closes": deep_bear_prior, "current_close": 101.5},
            "399006": {"prior_closes": deep_bear_prior, "current_close": 101.2},
            "000688": {"prior_closes": deep_bear_prior, "current_close": 97.0},
        }
    )
    assert r_breakout["deep_bear_active"] is True
    assert r_breakout["required_above"] == 3
    assert r_breakout["regime"] == "attack"
    assert r_breakout["regime_code"] == 2

    # 1/4 above MA60 (not deep bear) + 2/4 above MA20 -> normal attack (required_above=2)
    bull_prior = [90.0] * 40 + [100.0] * 19
    r_normal = compute_market_regime(
        {
            "000001": {"prior_closes": bull_prior, "current_close": 102.0},       # >MA20, >MA60
            "000300": {"prior_closes": deep_bear_prior, "current_close": 101.5},  # >MA20, <MA60
            "399006": {"prior_closes": deep_bear_prior, "current_close": 98.0},
            "000688": {"prior_closes": deep_bear_prior, "current_close": 97.0},
        }
    )
    assert r_normal["deep_bear_active"] is False
    assert r_normal["above_ma60_count"] == 1
    assert r_normal["required_above"] == 2
    assert r_normal["regime"] == "attack"
    assert r_normal["regime_code"] == 2

    # Backward compat: only 19 prior closes -> no MA60 window -> deep_bear_active False, required_above 2
    r_short = compute_market_regime(
        {
            "000001": {"prior_closes": [100.0] * 19, "current_close": 102.0},
            "000300": {"prior_closes": [100.0] * 19, "current_close": 101.5},
            "399006": {"prior_closes": [100.0] * 19, "current_close": 98.0},
            "000688": {"prior_closes": [100.0] * 19, "current_close": 97.0},
        }
    )
    assert r_short["deep_bear_active"] is False
    assert r_short["required_above"] == 2
    assert r_short["regime"] == "attack"



