"""Offline unit tests for Phase 4 no-lookahead backtest engine (zero live baostock calls)."""

from __future__ import annotations

import copy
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
    ds.raw_bars["600100"][days[25]].update({"preclose": ld24, "open": ld25, "high": round(ld25 * 1.03, 2), "low": ld25, "close": round(ld25 * 1.02, 2)})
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
