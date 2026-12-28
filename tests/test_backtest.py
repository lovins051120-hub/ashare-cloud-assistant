"""Offline unit tests for Phase 4 no-lookahead backtest engine (zero live baostock calls)."""

from __future__ import annotations

import copy
import json
from datetime import date, timedelta

import pytest

from ashare.backtest.engine import (
    BENCHMARK_TO_BS_CODE,
    BacktestDataset,
    convert_hfq_ma_to_raw,
    format_backtest_report,
    run_backtest_simulation,
)
from ashare.config import load_account_config, load_settings


def _synthetic_trading_days(n: int = 35, start: str = "2026-06-01") -> list[str]:
    days: list[str] = []
    cur = date.fromisoformat(start)
    while len(days) < n:
        if cur.weekday() < 5:
            days.append(cur.isoformat())
        cur += timedelta(days=1)
    return days


def _build_synthetic_dataset(days: list[str], *, hfq_factor: float = 5.0) -> BacktestDataset:
    """Build a deterministic SH+SZ synthetic dataset with controlled sentiment (~65) and strong Main-Board breakout."""
    raw_bars: dict[str, dict[str, dict]] = {}
    hfq_bars: dict[str, dict[str, dict]] = {}
    ipo_dates: dict[str, str] = {}
    dividends: dict[str, list[dict]] = {}
    benchmarks: dict[str, dict[str, dict]] = {bc: {} for bc in BENCHMARK_TO_BS_CODE}

    # Benchmarks steady +0.1% per day (399006 ChiNext stronger +0.8%/day to test underperformance alert)
    for bc in BENCHMARK_TO_BS_CODE:
        prev_c = 3000.0
        step = 1.008 if bc == "399006" else 1.001
        for d in days:
            cl = round(prev_c * step, 2)
            benchmarks[bc][d] = {"open": prev_c, "high": cl, "low": prev_c, "close": cl, "preclose": prev_c, "amount": 5e11}
            prev_c = cl

    # 10 synthetic breadth stocks (6 up, 4 down -> up_ratio=0.60, plus 3 limit-up ChiNext stocks -> sentiment ~65)
    for i in range(10):
        code = f"3000{i:02d}"
        ipo_dates[code] = "2020-01-01"
        raw_bars[code] = {}
        for d in days:
            pc = 10.00
            if i < 2:
                cl = 12.00  # 20% limit-up (non-Main-Board: feeds sentiment only, NEVER bought)
            elif i < 6:
                cl = 10.20
            else:
                cl = 9.90
            raw_bars[code][d] = {
                "open": pc,
                "high": max(pc, cl),
                "low": min(pc, cl),
                "close": cl,
                "preclose": pc,
                "volume": 100000,
                "amount": 1e8,
                "turn": 5.0,
                "tradestatus": 1,
                "isST": 0,
            }

    # ST stock (must NEVER be bought AND excluded from ZT counts)
    raw_bars["600999"] = {}
    hfq_bars["600999"] = {}
    ipo_dates["600999"] = "2020-01-01"
    for d in days:
        raw_bars["600999"][d] = {
            "open": 10.5,
            "high": 10.5,
            "low": 10.5,
            "close": 10.5,
            "preclose": 10.0,
            "volume": 200000,
            "amount": 2e8,
            "turn": 8.0,
            "tradestatus": 1,
            "isST": 1,
        }
        hfq_bars["600999"][d] = {"open": 10.5, "high": 10.5, "low": 10.5, "close": 10.5, "preclose": 10.0, "volume": 200000, "amount": 2e8}

    # Strong Main-Board stock 600100 with 5x historical HFQ factor (tests raw_ma5_equiv conversion!)
    raw_bars["600100"] = {}
    hfq_bars["600100"] = {}
    ipo_dates["600100"] = "2018-01-01"
    dividends["600100"] = []
    # 21 warm-up days flat around 10.00, then Day 22 breakout to 10.50 (+5%, volume 2x -> high proxy score)
    prev_raw = 10.00
    for idx, d in enumerate(days):
        if idx < 22:
            cl = round(10.00 + idx * 0.01, 2)
            amt = 2e8
        elif idx == 22:
            cl = round(prev_raw * 1.05, 2)  # +5%, plenty of headroom to +10% limit
            amt = 4.5e8  # vol_ratio > 2.0
        else:
            cl = round(prev_raw * 1.015, 2)
            amt = 3e8
        raw_bars["600100"][d] = {
            "open": prev_raw,
            "high": round(max(prev_raw, cl) * 1.005, 2),
            "low": round(min(prev_raw, cl) * 0.995, 2),
            "close": cl,
            "preclose": prev_raw,
            "volume": 300000,
            "amount": amt,
            "turn": 7.5,
            "tradestatus": 1,
            "isST": 0,
        }
        hfq_bars["600100"][d] = {
            "open": round(prev_raw * hfq_factor, 2),
            "high": round(max(prev_raw, cl) * 1.005 * hfq_factor, 2),
            "low": round(min(prev_raw, cl) * 0.995 * hfq_factor, 2),
            "close": round(cl * hfq_factor, 2),
            "preclose": round(prev_raw * hfq_factor, 2),
            "volume": 300000,
            "amount": amt,
        }
        prev_raw = cl

    return BacktestDataset(
        trading_days=days,
        raw_bars=raw_bars,
        hfq_bars=hfq_bars,
        ipo_dates=ipo_dates,
        dividends=dividends,
        benchmarks=benchmarks,
    )


def test_no_lookahead_future_mutation_leaves_day_t_identical() -> None:
    days = _synthetic_trading_days(32)
    ds1 = _build_synthetic_dataset(days, hfq_factor=5.0)
    ds2 = copy.deepcopy(ds1)

    day_t = days[22]
    # Wildly mutate ALL data on Day T+1 and beyond in ds2
    for future_d in days[23:]:
        for dmap in ds2.raw_bars.values():
            if future_d in dmap:
                dmap[future_d]["close"] *= 3.0
                dmap[future_d]["amount"] *= 10.0
        for dmap in ds2.hfq_bars.values():
            if future_d in dmap:
                dmap[future_d]["close"] *= 3.0

    cfg = load_account_config()
    settings = load_settings()
    r1 = run_backtest_simulation(ds1, start_date=days[21], end_date=days[-1], initial_capital=10000.0, account_cfg=cfg, settings_cfg=settings)
    r2 = run_backtest_simulation(ds2, start_date=days[21], end_date=days[-1], initial_capital=10000.0, account_cfg=cfg, settings_cfg=settings)

    # Day T signal & trades MUST be bit-for-bit identical despite future mutations!
    assert r1["daily_signals"][day_t] == r2["daily_signals"][day_t]
    assert "600100" in r1["daily_signals"][day_t]
    assert "600999" not in r1["daily_signals"][day_t]  # ST strictly excluded
    t1_upto = [t for t in r1["trades"] if t["trade_date"] <= day_t]
    t2_upto = [t for t in r2["trades"] if t["trade_date"] <= day_t]
    assert t1_upto == t2_upto


def test_hfq_ma_coordinate_conversion_and_corporate_action_continuity() -> None:
    # 5x HFQ factor: raw_close=10.00, hfq_close=50.00, hfq_ma5=48.00 -> raw_ma5_equiv=9.60
    raw_ma5 = convert_hfq_ma_to_raw(10.00, 50.00, 48.00)
    assert raw_ma5 == pytest.approx(9.60, abs=1e-4)

    # Test ex-dividend 5% cash payout on Day 24 while holding 600100 -> must NOT falsely stop out!
    days = _synthetic_trading_days(28)
    ds = _build_synthetic_dataset(days, hfq_factor=5.0)
    ex_day = days[24]
    pre_ex_close = ds.raw_bars["600100"][days[23]]["close"]
    div_ps = round(pre_ex_close * 0.05, 2)
    ex_prev = round(pre_ex_close - div_ps, 2)
    ds.dividends["600100"].append({"code": "600100", "ex_dividend_date": ex_day, "cash_div_per_share": div_ps, "stock_div_per_share": 0.0, "plan_profile": "现金分红"})
    ds.raw_bars["600100"][ex_day].update({"preclose": ex_prev, "open": ex_prev, "low": round(ex_prev * 0.99, 2), "high": round(ex_prev * 1.01, 2), "close": ex_prev})
    for later_d in days[25:]:
        ds.raw_bars["600100"][later_d].update({"preclose": ex_prev, "open": ex_prev, "low": round(ex_prev * 0.99, 2), "high": round(ex_prev * 1.01, 2), "close": ex_prev})

    res = run_backtest_simulation(ds, start_date=days[21], end_date=days[-1], initial_capital=10000.0)
    assert any(t["side"] == "DIVIDEND" and t["trade_date"] == ex_day for t in res["trades"])
    assert not any(t["side"] == "SELL" and t["trade_date"] == ex_day and t["trigger_source"] == "stop_loss" for t in res["trades"])


def test_consecutive_limit_down_rollover_open_t1_and_5_benchmark_report() -> None:
    days = _synthetic_trading_days(30)
    ds = _build_synthetic_dataset(days, hfq_factor=2.0)

    # Buy triggers on Day 22; on Day 23 & Day 24 stock crashes in two consecutive one-word limit-downs -> rolls over to Day 25 open!
    c22 = ds.raw_bars["600100"][days[22]]["close"]
    ld23 = round(c22 * 0.90, 2)
    ld24 = round(ld23 * 0.90, 2)
    ld25 = round(ld24 * 0.90, 2)
    ds.raw_bars["600100"][days[23]].update({"preclose": c22, "open": ld23, "high": ld23, "low": ld23, "close": ld23})
    ds.raw_bars["600100"][days[24]].update({"preclose": ld23, "open": ld24, "high": ld24, "low": ld24, "close": ld24})
    # Day 25 opens 1 tick above limit-down (unsealed at 09:30!) so rollover_sell fills at open clamped >= ld25
    ds.raw_bars["600100"][days[25]].update({"preclose": ld24, "open": round(ld25 + 0.01, 2), "high": round(ld25 * 1.03, 2), "low": ld25, "close": round(ld25 * 1.02, 2)})
    for d_k, px_k in ((days[23], ld23), (days[24], ld24), (days[25], round(ld25 * 1.02, 2))):
        ds.hfq_bars["600100"][d_k].update({"close": round(px_k * 2.0, 2)})

    res_close = run_backtest_simulation(ds, start_date=days[21], end_date=days[26], initial_capital=20000.0, benchmark_code="399006", entry_mode="close_t")
    sell_trades = [t for t in res_close["trades"] if t["side"] == "SELL"]
    assert len(sell_trades) == 1
    assert sell_trades[0]["trade_date"] == days[25]
    assert sell_trades[0]["trigger_source"] == "rollover_sell"
    assert sell_trades[0]["exec_price"] >= ld25  # Clamped >= limit_down!
    assert res_close["benchmark_code"] == "399006"
    assert res_close["underperformed_benchmark"] is True

    # Sensitivity check: open_t1 entry mode + report formatting (contains underperformance warning & never edits settings)
    res_open = run_backtest_simulation(ds, start_date=days[21], end_date=days[26], initial_capital=20000.0, benchmark_code="000001", entry_mode="open_t1")
    md = format_backtest_report(res_close, t1_open_res=res_open)
    assert "跑输基准提醒" in md
    assert "绝不自动覆写" in md
    assert "敏感性对照（T+1日开盘）" in md


def test_parse_tencent_dividend_dict_preclose_and_suspension_materialization() -> None:
    from ashare.backtest.http_loader import (
        build_multiplicative_hfq_bars,
        parse_tencent_dividend_dict,
        reconstruct_raw_bars_and_dividends,
    )

    ev1 = parse_tencent_dividend_dict(
        "600519",
        "2026-06-26",
        {"nd": "2025", "fh_sh": "280.242", "cqr": "2026-06-26", "FHcontent": "10派280.242元"},
    )
    assert ev1 is not None
    assert ev1["code"] == "600519"
    assert ev1["ex_dividend_date"] == "2026-06-26"
    assert ev1["cash_div_per_share"] == pytest.approx(28.0242, abs=1e-6)
    assert ev1["stock_div_per_share"] == pytest.approx(0.0, abs=1e-6)

    ev2 = parse_tencent_dividend_dict(
        "600100",
        "2026-05-15",
        {"FHcontent": "10派2.5元送3股转2股"},
    )
    assert ev2 is not None
    assert ev2["cash_div_per_share"] == pytest.approx(0.25, abs=1e-6)
    assert ev2["stock_div_per_share"] == pytest.approx(0.5, abs=1e-6)

    assert parse_tencent_dividend_dict("600100", "2026-05-15", {}) is None

    # Reconstruct raw bars: 2026-06-25 trading, 2026-06-26 ex-div cash 28.0242, 2026-06-29 suspended (missing), 2026-06-30 resumed
    tx_raw = [
        ["2026-06-25", "1207.00", "1212.10", "1215.00", "1205.00", "48000.00", {}, "0.39", "586048.18"],
        [
            "2026-06-26",
            "1199.00",
            "1168.63",
            "1199.00",
            "1168.10",
            "50066.00",
            {"fh_sh": "280.242", "FHcontent": "10派280.242元"},
            "0.40",
            "592201.41",
        ],
        ["2026-06-30", "1170.00", "1185.00", "1190.00", "1168.00", "42000.00", {}, "0.34", "495000.00"],
    ]
    all_tds = ["2026-06-25", "2026-06-26", "2026-06-29", "2026-06-30"]
    raw_map, divs = reconstruct_raw_bars_and_dividends(
        "600519",
        tx_raw,
        trading_days=all_tds,
    )
    assert raw_map["2026-06-26"]["preclose"] == pytest.approx(1184.08, abs=1e-4)
    assert raw_map["2026-06-26"]["volume"] == pytest.approx(5006600.0, abs=1e-2)
    assert raw_map["2026-06-26"]["amount"] == pytest.approx(5922014100.0, abs=1.0)
    assert raw_map["2026-06-29"]["tradestatus"] == 0
    assert raw_map["2026-06-29"]["volume"] == 0.0
    assert raw_map["2026-06-29"]["close"] == pytest.approx(1168.63, abs=1e-4)
    assert raw_map["2026-06-30"]["preclose"] == pytest.approx(1168.63, abs=1e-4)
    assert len(divs) == 1 and divs[0]["ex_dividend_date"] == "2026-06-26"

    # Regression: affine Tencent HFQ (hfq = 15.2625*raw + 35.71) must NOT corrupt non-dividend preclose,
    # and build_multiplicative_hfq_bars must preserve exact continuity across ex-dividend dates.
    affine_hfq = [
        ["2026-06-25", "18457.54", "18535.38", "18579.64", "18427.01", "48000.00"],
        ["2026-06-26", "18763.36", "18299.83", "18763.36", "18291.74", "50066.00"],
        ["2026-06-30", "18320.74", "18549.68", "18626.00", "18290.22", "42000.00"],
    ]
    raw_map2, divs2 = reconstruct_raw_bars_and_dividends(
        "600519",
        tx_raw,
        trading_days=all_tds,
        tx_hfq_rows=affine_hfq,
    )
    assert raw_map2["2026-06-30"]["preclose"] == pytest.approx(1168.63, abs=1e-4)

    mult_hfq = build_multiplicative_hfq_bars(raw_map2, divs2)
    assert "2026-06-29" not in mult_hfq  # suspended day excluded from MA series
    # Across 2026-06-26 ex-div (cash 28.0242 from 1212.10 -> ex_ref 1184.0758):
    # factor_after = 1212.10 / 1184.0758 -> convert_hfq_ma_to_raw converts 2026-06-25 close into 1184.0758!
    hfq_25 = mult_hfq["2026-06-25"]["close"]
    hfq_26 = mult_hfq["2026-06-26"]["close"]
    conv_25_to_26 = convert_hfq_ma_to_raw(1168.63, hfq_26, hfq_25)
    assert conv_25_to_26 == pytest.approx(1184.0758, abs=1e-3)
    # On non-dividend day 2026-06-30, factor is constant -> 2-day HFQ mean converts to exact 2-day raw mean!
    hfq_30 = mult_hfq["2026-06-30"]["close"]
    assert convert_hfq_ma_to_raw(1185.00, hfq_30, (hfq_26 + hfq_30) / 2.0) == pytest.approx((1168.63 + 1185.00) / 2.0, abs=1e-4)


def test_build_effective_account_cfg_high_commission_and_rules_preservation() -> None:
    from ashare.backtest.engine import build_effective_account_cfg
    from ashare.engine.screener import calc_min_economic_amount

    base_cfg = load_account_config()
    eff_hi = build_effective_account_cfg(base_cfg, commission_rate=0.0025, commission_min=5.0, max_positions=1)
    assert eff_hi["max_positions"] == 1
    assert eff_hi["fees"]["commission_rate"] == 0.0025
    assert eff_hi["fees"]["max_roundtrip_fee_pct"] >= 0.0065
    assert eff_hi["rules"]["st_limit_change_date"] == "2026-07-06"
    assert calc_min_economic_amount(eff_hi["fees"]) > 0

    eff_neg = build_effective_account_cfg(base_cfg, commission_rate=-0.01, commission_min=0.0)
    assert eff_neg["fees"]["commission_rate"] == 0.0
    assert eff_neg["fees"]["commission_min"] == 0.0
    assert calc_min_economic_amount(eff_neg["fees"]) == 1


def test_open_t1_two_phase_no_intraday_lookahead_and_three_bug_fixes() -> None:
    from ashare.backtest.engine import extract_backtest_pack, run_pack_backtest_simulation

    days = _synthetic_trading_days(28, start="2026-06-01")
    ds = _build_synthetic_dataset(days, hfq_factor=2.0)

    # Add 3 extra Main Board stocks on breakout Day 22:
    # 1) 600201 expensive (80元, higher score than 600100 -> unaffordable for 3000元!)
    # 2) 600202 becomes ST on Day 23 -> MUST be skipped on open_t1!
    # 3) 600203 goes ex-div 2.00元/股 on Day 23 -> tests ex-div coordinate adjustment on open_t1!
    def _add_breakout_stock(code: str, base_px: float, turn: float, vol_mult: float) -> None:
        ds.raw_bars[code] = {}
        ds.hfq_bars[code] = {}
        ds.ipo_dates[code] = "2018-01-01"
        ds.dividends[code] = []
        ds.stock_names[code] = f"测试{code}"
        prev_raw = base_px
        for idx, d in enumerate(days):
            if idx < 22:
                cl = round(base_px + idx * (base_px * 0.001), 2)
                amt = 2.0e8
                tr_val = 1.0  # Below 1.5% threshold before breakout Day 22
            elif idx == 22:
                cl = round(prev_raw * 1.055, 2)
                amt = 2.0e8 * vol_mult
                tr_val = turn
            else:
                cl = round(prev_raw * 1.01, 2)
                amt = 2.5e8
                tr_val = turn
            ds.raw_bars[code][d] = {
                "open": prev_raw,
                "high": round(max(prev_raw, cl) * 1.005, 2),
                "low": round(min(prev_raw, cl) * 0.995, 2),
                "close": cl,
                "preclose": prev_raw,
                "volume": 300000,
                "amount": amt,
                "turn": tr_val,
                "tradestatus": 1,
                "isST": 0,
            }
            ds.hfq_bars[code][d] = {
                "open": round(prev_raw * 2.0, 2),
                "high": round(max(prev_raw, cl) * 1.005 * 2.0, 2),
                "low": round(min(prev_raw, cl) * 0.995 * 2.0, 2),
                "close": round(cl * 2.0, 2),
                "preclose": round(prev_raw * 2.0, 2),
                "volume": 300000,
                "amount": amt,
            }
            prev_raw = cl

    _add_breakout_stock("600201", 80.0, 8.0, 2.8)  # Highest amount/score, 80元/股 (unaffordable for 4000元)
    _add_breakout_stock("600202", 9.5, 8.0, 2.7)   # Affordable, turns ST on Day 23!
    _add_breakout_stock("600203", 10.0, 8.0, 2.6)  # Ex-div 2.00 on Day 23 -> ~8.8元, 400 shares = ~3520 >= a_min(2875)!
    for d_st in days[23:]:
        ds.raw_bars["600202"][d_st]["isST"] = 1

    # Day 23 ex-dividend 2.00元/股 on 600203 (prev Day 22 close -> ex preclose = c22 - 2.00)
    c22_203 = ds.raw_bars["600203"][days[22]]["close"]
    ex_pc_203 = round(c22_203 - 2.00, 2)
    ds.dividends["600203"].append(
        {"code": "600203", "ex_dividend_date": days[23], "cash_div_per_share": 2.00, "stock_div_per_share": 0.0}
    )
    ds.raw_bars["600203"][days[23]].update(
        {"preclose": ex_pc_203, "open": round(ex_pc_203 * 1.005, 2), "high": round(ex_pc_203 * 1.02, 2), "low": round(ex_pc_203 * 0.99, 2), "close": round(ex_pc_203 * 1.01, 2)}
    )
    prev_ex = round(ex_pc_203 * 1.01, 2)
    for later_d in days[24:]:
        nxt_ex = round(prev_ex * 1.005, 2)
        ds.raw_bars["600203"][later_d].update(
            {"preclose": prev_ex, "open": prev_ex, "high": round(nxt_ex * 1.005, 2), "low": round(prev_ex * 0.995, 2), "close": nxt_ex}
        )
        prev_ex = nxt_ex

    pack = extract_backtest_pack(ds, start_date=days[21], end_date=days[-1])

    # Bug 1 + Bug 2 + Bug 3 test with 4000元 capital & max_positions=1:
    # 600201 (80元) unaffordable -> skipped; 600202 newly ST on Day 23 -> skipped; 600203 ex-div open_p <= adj_max_buy -> BOUGHT with adjusted stop_loss < exec_price!
    cfg_1slot = dict(load_account_config(), max_positions=1)
    res_small = run_pack_backtest_simulation(
        pack,
        start_date=days[21],
        end_date=days[25],
        initial_capital=4000.0,
        entry_mode="open_t1",
        account_cfg=cfg_1slot,
    )
    buys = [t for t in res_small["trades"] if t["side"] == "BUY"]
    assert len(buys) == 1
    assert buys[0]["code"] == "600203"
    assert buys[0]["trade_date"] == days[23]
    # Verify stop-loss wasn't falsely computed from unadjusted ~10.00 ma5 (which would stop out immediately on Day 24!)
    sells_day24 = [t for t in res_small["trades"] if t["side"] == "SELL" and t["trade_date"] == days[24] and t["trigger_source"] == "stop_loss"]
    assert sells_day24 == []

    # Now test two-phase NO intraday lookahead:
    # Buy 600203 on Day 23 (1 slot full). On Day 24, 600203 sells at 15:00 close_exit (max_hold=1).
    # Because 600203 wasn't sold at 09:30 open (only at 15:00 close!), Day 24 MUST have ZERO BUY trades!
    ds2 = copy.deepcopy(ds)
    pack2 = extract_backtest_pack(ds2, start_date=days[21], end_date=days[-1], max_hold_trading_days=1)
    res_nl = run_pack_backtest_simulation(
        pack2,
        start_date=days[21],
        end_date=days[25],
        initial_capital=4000.0,
        entry_mode="open_t1",
        account_cfg=cfg_1slot,
        max_hold_trading_days=1,
    )
    # On Day 24, 600203 sells at close_exit; Day 24 MUST have ZERO BUY trades (cannot buy 09:30 open using 15:00 close proceeds!)
    assert not any(t["side"] == "BUY" and t["trade_date"] == days[24] for t in res_nl["trades"])


def test_monthly_shard_full_month_bars_carry_over_closed_ld_and_incremental(tmp_path) -> None:
    from ashare.backtest.engine import extract_backtest_pack, run_pack_backtest_simulation
    from ashare.backtest.pack import (
        load_monthly_shards,
        merge_monthly_shards,
        split_pack_into_monthly_shards,
        write_monthly_shards,
    )

    # 3 calendar months: 2026-06 (22d warm-up + late-June signal), 2026-07 (crosses 2026-07-06 ST boundary + closed_ld on last day of July), 2026-08 (rollover sell + suspension + ex-div)
    days = _synthetic_trading_days(70, start="2026-05-15")
    ds = _build_synthetic_dataset(days, hfq_factor=2.0)
    ds.stock_names["600100"] = "测试主板龙"

    # Find last day of June & July
    june_days = [d for d in days if d.startswith("2026-06")]
    july_days = [d for d in days if d.startswith("2026-07")]
    aug_days = [d for d in days if d.startswith("2026-08")]
    assert june_days and july_days and aug_days

    # Make 600100 break out on LAST trading day of June (cross-month open_t1 into July!)
    j_last = june_days[-1]
    j_idx = days.index(j_last)
    prev_c = ds.raw_bars["600100"][days[j_idx - 1]]["close"]
    c_jlast = round(prev_c * 1.055, 2)
    ds.raw_bars["600100"][j_last].update({"preclose": prev_c, "open": prev_c, "high": round(c_jlast * 1.005, 2), "low": prev_c, "close": c_jlast, "amount": 5.0e8, "turn": 8.0})
    ds.hfq_bars["600100"][j_last].update({"close": round(c_jlast * 2.0, 2)})

    # Keep 600100 steady for 9 days in July, then on Day 10 (hold_days==10) hit non-one-word closed_ld (high > ld, close == ld) -> rollover to next trading day!
    # Also simulate a suspended day with ex-dividend right inside the hold!
    cur_c = c_jlast
    for k, jd in enumerate(july_days):
        if k == 3:
            # Suspended day with explicit cash dividend!
            ex_pc = round(cur_c - 0.20, 2)
            ds.dividends["600100"].append({"code": "600100", "ex_dividend_date": jd, "cash_div_per_share": 0.20, "stock_div_per_share": 0.0})
            ds.raw_bars["600100"][jd].update({"preclose": ex_pc, "open": ex_pc, "high": ex_pc, "low": ex_pc, "close": ex_pc, "volume": 0, "tradestatus": 0})
            ds.hfq_bars["600100"][jd].update({"close": round(cur_c * 2.0, 2)})
            cur_c = ex_pc
        elif k == 10:
            # Non-one-word closed_ld on 10th trading day of July (open slightly below prev, high > ld, close == ld)
            ld = round(cur_c * 0.90, 2)
            ds.raw_bars["600100"][jd].update({"preclose": cur_c, "open": round(cur_c * 0.98, 2), "high": round(cur_c * 0.99, 2), "low": ld, "close": ld, "volume": 200000, "tradestatus": 1})
            ds.hfq_bars["600100"][jd].update({"close": round(ld * 2.0, 2)})
            cur_c = ld
        else:
            nxt = round(cur_c * 1.003, 2)
            ds.raw_bars["600100"][jd].update({"preclose": cur_c, "open": cur_c, "high": round(nxt * 1.005, 2), "low": round(cur_c * 0.995, 2), "close": nxt, "volume": 300000, "tradestatus": 1})
            ds.hfq_bars["600100"][jd].update({"close": round(nxt * 2.0, 2)})
            cur_c = nxt

    start_d = june_days[0]
    end_d = aug_days[-1]
    full_pack = extract_backtest_pack(ds, start_date=start_d, end_date=end_d)
    index, shards = split_pack_into_monthly_shards(full_pack, version="20261226-1")

    assert set(shards.keys()) == {"2026-06", "2026-07", "2026-08"}
    assert index["trading_days"] == [d for d in days if start_d <= d <= end_d]
    # Direct 6-digit code keys (no stockIdx) and flat benchmark close arrays
    assert isinstance(shards["2026-06"]["stocks"], dict)
    assert isinstance(shards["2026-06"]["benchmarks"]["000001"][0], (int, float))
    assert any(item[0] == "600100" for item in shards["2026-06"]["carry_over"])

    # Write shards, reload, merge, and compare bit-for-bit against full unsharded run_backtest_simulation
    write_monthly_shards(tmp_path, index, shards, keep_months=13)
    loaded_idx, merged_pack = load_monthly_shards(tmp_path, start_date=start_d, end_date=end_d)
    assert loaded_idx["end_date"] == end_d

    for mode in ("close_t", "open_t1"):
        for cap in (3000.0, 20000.0):
            r_full = run_backtest_simulation(ds, start_date=start_d, end_date=end_d, initial_capital=cap, entry_mode=mode)
            r_shard = run_pack_backtest_simulation(merged_pack, start_date=start_d, end_date=end_d, initial_capital=cap, entry_mode=mode)
            assert r_shard["summary"] == r_full["summary"]
            assert r_shard["nav_curve"] == r_full["nav_curve"]
            assert r_shard["trades"] == r_full["trades"]
            # Ensure DIVIDEND rows carry fee_total=0.0 and name
            for tr in r_shard["trades"]:
                assert "fee_total" in tr and "name" in tr

    # Missing bar guard MUST raise explicit ValueError (never silently freeze!)
    broken_pack = copy.deepcopy(merged_pack)
    broken_pack["bars"]["600100"] = [b for b in broken_pack["bars"]["600100"] if broken_pack["days"][b[0]] != july_days[1]]
    with pytest.raises(ValueError, match="回测数据包缺失持仓股行情"):
        run_pack_backtest_simulation(broken_pack, start_date=j_last, end_date=july_days[5], initial_capital=20000.0, entry_mode="close_t")

    # Negative max_hold_trading_days MUST raise ValueError; bounded pack (>0) rejects exceeding pack limit
    with pytest.raises(ValueError, match="max_hold_trading_days"):
        run_pack_backtest_simulation(merged_pack, start_date=start_d, end_date=end_d, initial_capital=20000.0, max_hold_trading_days=-1)
    bounded_pack = dict(merged_pack, max_hold_trading_days=10)
    with pytest.raises(ValueError, match="max_hold_trading_days"):
        run_pack_backtest_simulation(bounded_pack, start_date=start_d, end_date=end_d, initial_capital=20000.0, max_hold_trading_days=15)

    # Prune keep_months=2 omits oldest 2026-06 & writes immutable v/<build_id>/2026-07.json & 2026-08.json
    write_monthly_shards(tmp_path, index, shards, keep_months=2)
    pruned_idx = json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))
    assert [m["ym"] for m in pruned_idx["months"]] == ["2026-07", "2026-08"]
    bid = pruned_idx["build_id"]
    assert not (tmp_path / "v" / bid / "2026-06.json").exists()
    assert (tmp_path / "v" / bid / "2026-07.json").exists()
    assert (tmp_path / "v" / bid / "2026-08.json").exists()
    assert pruned_idx["start_date"] == july_days[0]

    # Incremental update test: preserve frozen 2026-07 version when refreshing only 2026-08, and holiday no-op check
    import importlib.util
    from ashare.calendar import TradingCalendar

    spec = importlib.util.spec_from_file_location("build_backtest_pack", "scripts/build_backtest_pack.py")
    assert spec and spec.loader
    cli_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli_mod)

    cal = TradingCalendar.load()
    noop_plan = cli_mod._compute_incremental_plan(tmp_path, target_end_date=aug_days[-1], cal=cal)
    assert noop_plan["noop"] is True

    # Refresh only August with new version -> July version MUST stay untouched ("20261226-1")!
    aug_pack = extract_backtest_pack(ds, start_date=aug_days[0], end_date=aug_days[-1], extra_codes={"600100"})
    aug_idx, aug_shards = split_pack_into_monthly_shards(aug_pack, version="20261228-2", prior_carry_over=shards["2026-07"]["carry_over"])
    write_monthly_shards(tmp_path, aug_idx, aug_shards, keep_months=13, preserve_existing_unmodified=True)
    updated_idx = json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))
    versions_by_ym = {m["ym"]: m["version"] for m in updated_idx["months"]}
    assert versions_by_ym["2026-07"] == "20261226-1"
    assert versions_by_ym["2026-08"] == "20261228-2"


def test_backtest_regime_trailing_no_lookahead_ma10_carry_over_and_drawdown_modes() -> None:
    from ashare.backtest.engine import extract_backtest_pack, run_pack_backtest_simulation
    from ashare.backtest.pack import merge_monthly_shards, split_pack_into_monthly_shards

    # 1. Long 25-day bull trend across 2 month boundaries (2026-06 -> 2026-07 -> 2026-08):
    #    Tests precomputed market_regime, unlimited hold (>10d), MA10-survival carry_over, and trailing_profit exit!
    days = _synthetic_trading_days(72, start="2026-05-15")
    ds = _build_synthetic_dataset(days, hfq_factor=2.0)
    # Ramp 600100 up +1.5%/day for 25 days from Day 22 (well above +20% -> trailing_2), then drop -7% to trigger trailing_profit
    prev_r = 10.00
    for idx, d in enumerate(days):
        if idx < 22:
            cl = round(10.00 + idx * 0.01, 2)
            op, hi, lo = prev_r, round(cl * 1.005, 2), round(prev_r * 0.995, 2)
            amt = 2.0e8
        elif idx == 22:
            # Put huge intraday high spike (10.90) on buy day to verify close_t does NOT leak pre-buy intraday high into peak_price!
            cl = round(prev_r * 1.045, 2)
            op, hi, lo = prev_r, round(prev_r * 1.09, 2), round(prev_r * 0.995, 2)
            amt = 5.0e8
        elif 23 <= idx <= 47:
            cl = round(prev_r * 1.014, 2)
            op, hi, lo = prev_r, round(cl * 1.004, 2), round(prev_r * 0.996, 2)
            amt = 3.0e8
        elif idx == 48:
            # Drop -7% intraday to hit trailing_2 stop (peak * 0.94)
            cl = round(prev_r * 0.93, 2)
            op, hi, lo = round(prev_r * 0.99, 2), round(prev_r * 0.995, 2), round(prev_r * 0.925, 2)
            amt = 4.0e8
        else:
            cl = round(prev_r * 0.995, 2)
            op, hi, lo = prev_r, round(prev_r * 1.002, 2), round(cl * 0.995, 2)
            amt = 2.0e8
        ds.raw_bars["600100"][d] = {
            "open": op, "high": hi, "low": lo, "close": cl, "preclose": prev_r,
            "volume": 300000, "amount": amt, "turn": 7.5, "tradestatus": 1, "isST": 0,
        }
        ds.hfq_bars["600100"][d] = {
            "open": round(op * 2.0, 2), "high": round(hi * 2.0, 2), "low": round(lo * 2.0, 2),
            "close": round(cl * 2.0, 2), "preclose": round(prev_r * 2.0, 2), "volume": 300000, "amount": amt,
        }
        prev_r = cl

    full_pack = extract_backtest_pack(ds, start_date=days[21], end_date=days[-1])
    assert "market_regime" in full_pack
    assert len(full_pack["market_regime"]) == len(full_pack["days"])
    assert full_pack["max_hold_trading_days"] == 0
    assert full_pack["market_regime"][0] == 2  # Warmup 4/4 indices rising -> attack

    idx_obj, shards = split_pack_into_monthly_shards(full_pack, version="20261226-v2")
    merged = merge_monthly_shards(idx_obj, shards)
    assert merged["market_regime"] == full_pack["market_regime"]

    res_win = run_pack_backtest_simulation(
        merged,
        initial_capital=20000.0,
        entry_mode="close_t",
        account_cfg=dict(load_account_config(), max_positions=1),
        drawdown_mode="cooldown",
    )
    assert res_win["summary"]["total_return_pct"] > 25.0  # Held 25+ days past old +8% & 10-day caps!
    sells = [t for t in res_win["trades"] if t["side"] == "SELL"]
    assert len(sells) == 1
    assert sells[0]["trigger_source"] == "trailing_profit"
    assert sells[0]["trade_date"] == days[48]

    # 2. Verify close_t buy-day intraday high spike does NOT leak into next day's breakeven stop!
    #    On Day 22, close=10.67, high=11.13 (+4.3% above close, but +9% above prev_close); if pre-buy high leaked,
    #    stop would ratchet to breakeven on Day 22 EOD. Check synthetic pack where Day 22 high is +15% above close!
    leak_pack = {
        "schema_version": 1,
        "max_hold_trading_days": 0,
        "strategy": load_settings()["strategy"],
        "days": ["2026-06-01", "2026-06-02", "2026-06-03"],
        "sentiment": [65.0, 65.0, 65.0],
        "market_regime": [2, 2, 2],
        "benchmarks": {bc: [3000.0, 3010.0, 3020.0] for bc in BENCHMARK_TO_BS_CODE},
        "stocks": {"600100": "测试防偷看"},
        "daily_candidates": [
            [["600100", 85.0, 9.9, 10.15, 9.50, 0.0]],
            [],
            [],
        ],
        "bars": {
            "600100": [
                # Day 0: intraday high spiked to 11.50 (+15%!), closed at 10.00 -> close_t buys at 10.01
                [0, 10.00, 11.50, 9.95, 10.00, 9.90, 9.80, 1],
                # Day 1: dips to 9.85 (> initial stop 9.50, < bogus trailing_1 10.70!) -> MUST NOT sell!
                [1, 9.95, 10.10, 9.85, 10.05, 10.00, 9.80, 1],
                [2, 10.05, 10.20, 10.00, 10.15, 10.05, 9.85, 1],
            ]
        },
        "dividends": {},
    }
    res_leak = run_pack_backtest_simulation(leak_pack, initial_capital=20000.0, entry_mode="close_t")
    assert [t["side"] for t in res_leak["trades"]] == ["BUY"]  # ZERO bogus Day 1 stop-out!

    # 3. Verify drawdown_mode ("cooldown" vs "lock" vs "off") & immutable global max_drawdown_pct
    dd_days = _synthetic_trading_days(22, start="2026-06-01")
    dd_pack = {
        "schema_version": 1,
        "max_hold_trading_days": 0,
        "strategy": load_settings()["strategy"],
        "days": dd_days,
        "sentiment": [65.0] * len(dd_days),
        "market_regime": [2] * len(dd_days),
        "benchmarks": {bc: [3000.0] * len(dd_days) for bc in BENCHMARK_TO_BS_CODE},
        "stocks": {"600101": "暴跌股", "600102": "重启股"},
        "daily_candidates": [
            [["600101", 85.0, 9.9, 10.15, 9.40, 0.0]] if i == 0 else ([["600102", 85.0, 9.9, 10.15, 9.40, 0.0]] if i in (5, 16) else [])
            for i in range(len(dd_days))
        ],
        "bars": {
            "600101": [
                [0, 10.00, 10.05, 9.95, 10.00, 9.90, 9.80, 1],
                # Day 1 & Day 2 one-word limit downs -> Day 3 opens -20% below cost -> triggers >15% pause on Day 3!
                [1, 9.00, 9.00, 9.00, 9.00, 10.00, 9.80, 1],
                [2, 8.10, 8.10, 8.10, 8.10, 9.00, 9.80, 1],
                [3, 8.10, 8.40, 8.05, 8.20, 8.10, 9.50, 1],
            ],
            "600102": [
                [i, 10.00, 10.20, 9.95, 10.10, 10.00, 9.90, 1] for i in range(5, len(dd_days))
            ],
        },
        "dividends": {},
    }
    cfg_1 = dict(load_account_config(), max_positions=1)
    r_cd = run_pack_backtest_simulation(dd_pack, initial_capital=20000.0, entry_mode="close_t", account_cfg=cfg_1, drawdown_mode="cooldown")
    r_lk = run_pack_backtest_simulation(dd_pack, initial_capital=20000.0, entry_mode="close_t", account_cfg=cfg_1, drawdown_mode="lock")
    r_of = run_pack_backtest_simulation(dd_pack, initial_capital=20000.0, entry_mode="close_t", account_cfg=cfg_1, drawdown_mode="off")

    assert r_cd["summary"]["pause_events_count"] == 1
    assert r_cd["summary"]["resume_events_count"] == 1
    assert any(t["side"] == "RISK_PAUSE" for t in r_cd["trades"])
    assert any(t["side"] == "RISK_RESUME" for t in r_cd["trades"])
    # Bought 600102 on Day 16 AFTER cooldown resume, NOT on Day 5 during cooldown!
    assert [t["code"] for t in r_cd["trades"] if t["side"] == "BUY"] == ["600101", "600102"]
    assert r_cd["summary"]["max_drawdown_pct"] > 15.0  # Immutable global max DD preserved!

    # Lock mode NEVER resumes and NEVER buys 600102
    assert r_lk["summary"]["pause_events_count"] == 1
    assert r_lk["summary"]["resume_events_count"] == 0
    assert [t["code"] for t in r_lk["trades"] if t["side"] == "BUY"] == ["600101"]

    # Off mode buys 600102 immediately on Day 5 with zero pause events
    assert r_of["summary"]["pause_events_count"] == 0
    assert any(t["side"] == "BUY" and t["code"] == "600102" and t["trade_date"] == dd_days[5] for t in r_of["trades"])


def test_round_trip_sell_return_pct_corporate_action_and_open_positions() -> None:
    from ashare.backtest.engine import run_pack_backtest_simulation
    from ashare.engine.screener import round_half_up

    days = ["2026-06-01", "2026-06-02", "2026-06-03", "2026-06-04"]
    pack = {
        "schema_version": 1,
        "max_hold_trading_days": 0,
        "strategy": load_settings()["strategy"],
        "days": days,
        "sentiment": [65.0, 65.0, 65.0, 65.0],
        "market_regime": [2, 2, 2, 2],
        "benchmarks": {bc: [3000.0, 3010.0, 3020.0, 3030.0] for bc in BENCHMARK_TO_BS_CODE},
        "stocks": {"600200": "除权测试股", "600201": "尾日开仓股"},
        "daily_candidates": [
            [["600200", 88.0, 19.8, 20.30, 19.00, 0.0]],
            [],
            [],
            [["600201", 86.0, 9.9, 10.20, 9.50, 0.0]],
        ],
        "bars": {
            "600200": [
                # Day 0: buy at close 20.00 (+0.1% slip -> 20.02)
                [0, 19.90, 20.10, 19.85, 20.00, 19.80, 19.60, 1],
                # Day 1: ex-dividend (1.00 cash + 0.5 stock split -> pre_close 12.67), rallies to 14.00
                [1, 13.50, 14.20, 13.40, 14.00, 12.67, 13.20, 1],
                # Day 2: dips below MA10 (14.10) at close 13.80 -> exits at close with profit!
                [2, 14.00, 14.05, 13.70, 13.80, 14.00, 14.10, 1],
                [3, 13.80, 13.90, 13.60, 13.75, 13.80, 14.00, 1],
            ],
            "600201": [
                [3, 10.00, 10.10, 9.90, 10.00, 9.95, 9.80, 1],
            ],
        },
        "dividends": {
            "600200": [[1, 1.00, 0.5]],
        },
    }
    cfg_1 = dict(load_account_config(), max_positions=1)
    res = run_pack_backtest_simulation(pack, initial_capital=20000.0, entry_mode="close_t", account_cfg=cfg_1)

    buy_trades = [t for t in res["trades"] if t["side"] == "BUY" and t["code"] == "600200"]
    sell_trades = [t for t in res["trades"] if t["side"] == "SELL" and t["code"] == "600200"]
    assert len(buy_trades) == 1 and len(sell_trades) == 1
    bt0 = buy_trades[0]
    st0 = sell_trades[0]

    assert st0["buy_date"] == "2026-06-01"
    assert st0["buy_price"] == bt0["exec_price"]
    assert st0["cost_price"] < bt0["exec_price"]
    assert st0["had_corporate_action"] is True
    assert st0["cash_div_received"] == round_half_up(bt0["shares"] * 1.00, 2)
    assert st0["hold_trading_days"] == 2
    # Denominator MUST be original entry_cost_total (bt0["net_amount"]), NOT shrunk post-dividend basis
    expected_ret = round_half_up((st0["realized_pnl"] / bt0["net_amount"]) * 100.0, 2)
    assert st0["return_pct"] == expected_ret
    assert st0["return_pct"] > 0

    # Day 3 bought 600201 and remained open -> open_positions populated with hold_trading_days == 0
    assert "open_positions" in res
    assert len(res["open_positions"]) == 1
    op = res["open_positions"][0]
    assert op["code"] == "600201"
    assert op["name"] == "尾日开仓股"
    assert op["buy_date"] == "2026-06-04"
    assert op["hold_trading_days"] == 0
    assert op["had_corporate_action"] is False
    assert op["last_close"] == 10.00
    assert isinstance(op["unrealized_pnl"], float)
    assert isinstance(op["return_pct"], float)


def test_extract_backtest_pack_applies_deep_bear_ma60_escalation() -> None:
    """When all 4 core benchmarks sit below MA60, 2/4 > MA20 MUST become caution (1), not attack (2)."""
    from ashare.backtest.engine import extract_backtest_pack

    days = _synthetic_trading_days(65, start="2026-01-05")
    ds = _build_synthetic_dataset(days, hfq_factor=1.0)
    # Construct 40 high days (120) then 19 lower days (100), then final day: 2/4 at 102 (>MA20, <MA60), 2/4 at 98 (<MA20, <MA60)
    for idx, d in enumerate(days):
        for bc in ("000001", "000300", "399006", "000688", "399001"):
            if idx < 40:
                px = 120.0
            elif idx < 59:
                px = 100.0
            else:
                px = 102.0 if bc in ("000001", "000300") else 98.0
            ds.benchmarks[bc][d] = {"close": px, "amount": 5e11}

    pack = extract_backtest_pack(ds, start_date=days[59], end_date=days[-1])
    assert pack["strategy"]["market_regime_deep_bear_ma_window"] == 60
    assert pack["strategy"]["market_regime_deep_bear_attack_min_above"] == 3
    # Day 59: 0/4 > MA60 and 2/4 > MA20 -> MUST be downgraded to 1 (caution), NOT 2 (attack)
    assert pack["market_regime"][0] == 1



