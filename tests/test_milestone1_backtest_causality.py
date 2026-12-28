"""Milestone 1 Backtest Causality RED->GREEN tests: exact 4-cell synthetic tables, 09:30 limit isolation, exposure_pct, Py<->JS parity."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from ashare.backtest.engine import run_pack_backtest_simulation

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_synthetic_4cell_pack(
    *,
    code: str = "800001",
    p_d0_close: float = 10.00,
    p_d1_open: float = 11.00,
    p_d1_close: float = 11.50,
    p_d2_close: float = 12.00,
    p_d3_open: float = 9.00,
    max_buy_price: float = 11.00,
) -> dict[str, Any]:
    """Synthetic 5-day pack for exact 4-cell causality verification (every day's prev_close == prior close)."""
    return {
        "schema_version": 1,
        "start_date": "2026-01-05",
        "end_date": "2026-01-09",
        "score_benchmark": "000001",
        "max_hold_trading_days": 0,
        "strategy": {
            "sentiment_buy_min": 45.0,
            "sentiment_buy_max": 82.0,
            "min_stock_score": 72.0,
            "stop_loss_min_pct": 0.50,
            "stop_loss_max_pct": 0.50,
            "take_profit_mode": "trailing",
            "take_profit_pct": 0.0,
            "breakeven_trigger_pct": 5.0,
            "trailing_tier1_trigger_pct": 5.0,
            "trailing_tier2_trigger_pct": 5.0,
            "ma10_exit_enabled": True,
            "st_limit_change_date": "2026-07-06",
        },
        "days": ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09"],
        "sentiment": [65.0, 40.0, 40.0, 40.0, 40.0],
        "market_regime": [2, 2, 2, 2, 2],
        "benchmarks": {
            "000001": [3500.0, 3500.0, 3500.0, 3500.0, 3500.0],
            "000300": [3900.0, 3900.0, 3900.0, 3900.0, 3900.0],
            "399001": [10000.0, 10000.0, 10000.0, 10000.0, 10000.0],
            "399006": [2100.0, 2100.0, 2100.0, 2100.0, 2100.0],
            "000688": [1200.0, 1200.0, 1200.0, 1200.0, 1200.0],
        },
        "stocks": {code: "合成测试股"},
        "daily_candidates": [
            [[code, 90.0, 9.50, max_buy_price, 1.00, 0.0]],
            [],
            [],
            [],
            [],
        ],
        "bars": {
            code: [
                # [day_idx, open, high, low, close, preclose, raw_ma10, flags]
                [0, p_d0_close, p_d0_close, p_d0_close, p_d0_close, p_d0_close, 8.00, 1],
                [1, p_d1_open, max(p_d1_open, p_d1_close), min(p_d1_open, p_d1_close), p_d1_close, p_d0_close, 8.00, 1],
                [2, p_d2_close, p_d2_close, p_d2_close, p_d2_close, p_d1_close, p_d2_close + 1.00, 1],  # close < MA10 -> exit signal!
                [3, p_d3_open, p_d3_open, p_d3_open, p_d3_open, p_d2_close, p_d2_close + 1.00, 1],
                [4, p_d3_open, p_d3_open, p_d3_open, p_d3_open, p_d3_open, p_d2_close + 1.00, 1],
            ]
        },
        "dividends": {},
    }


def _zero_fee_cfg() -> dict[str, Any]:
    return {
        "max_positions": 1,
        "lot_size": 100,
        "fees": {
            "commission_rate": 0.0,
            "commission_min": 0.0,
            "transfer_fee_rate": 0.0,
            "sell_stamp_duty_rate": 0.0,
            "max_roundtrip_fee_pct": 0.05,
            "slippage_one_way_pct": 0.0,
        },
        "rules": {
            "t_plus_one": True,
            "main_board_limit_pct": 0.10,
            "st_limit_before_change_pct": 0.05,
            "st_limit_after_change_pct": 0.10,
            "st_limit_change_date": "2026-07-06",
        },
        "risk": {
            "sizing_mode": "small_cap_monotonic",
            "elastic_single_lot_max_equity_pct": 1.0,
            "normal_single_position_max_pct": 1.0,
            "defensive_max_total_exposure_pct": 1.0,
            "defensive_max_single_position_pct": 1.0,
            "caution_drawdown_pct": 0.50,
            "max_drawdown_pause_pct": 0.90,
            "cooldown_trading_days": 10,
            "resume_min_sentiment": 50.0,
            "resume_require_attack_regime": False,
        },
    }


def test_four_cell_exact_synthetic_golden_tables_python_and_js() -> None:
    """Exact reviewer 4-cell synthetic tables (Python & JS bit-for-bit identical):
    1) Wide-limit exact table (buy 10 vs 11, sell 12 vs 9):
       - Case 1 (cash=1500, 100 shares): A=+200, B=+100, C=-100, D=-200 -> entry=-100, exit=-300, inter=0, D-A=-400
       - Case 2 (cash=1000 only):        A=+200, B=0,    C=-100, D=0    -> entry=-200, exit=-300, inter=+300, D-A=-200
    2) Main Board 600001 ±10% table (buy 10.00 vs 10.50, sell 11.00 vs 10.00):
       - Case 1 (cash=1500): A=+100, B=+50, C=0, D=-50
       - Case 2 (cash=1020): A=+100, B=0,   C=0, D=0
    """
    pack_exact = _make_synthetic_4cell_pack(code="800001", p_d0_close=10.00, p_d1_open=11.00, p_d1_close=11.50, p_d2_close=12.00, p_d3_open=9.00, max_buy_price=11.00)
    pack_mb = _make_synthetic_4cell_pack(code="600001", p_d0_close=10.00, p_d1_open=10.50, p_d1_close=10.80, p_d2_close=11.00, p_d3_open=10.00, max_buy_price=10.50)
    cfg = _zero_fee_cfg()

    def _run_4(pack: dict[str, Any], capital: float) -> dict[str, float]:
        out: dict[str, float] = {}
        for label, em, xm in [
            ("A", "close_t", "close_t"),
            ("B", "open_t1", "close_t"),
            ("C", "close_t", "open_t1"),
            ("D", "open_t1", "open_t1"),
        ]:
            r = run_pack_backtest_simulation(
                pack,
                initial_capital=capital,
                entry_mode=em,
                exit_mode=xm,
                drawdown_mode="off",
                max_positions=1,
                account_cfg=cfg,
            )
            assert "exposure_pct" in r["nav_curve"][-1]
            assert "market_value" in r["nav_curve"][-1]
            assert "cycle_drawdown_pct" in r["nav_curve"][-1]
            assert "global_drawdown_pct" in r["nav_curve"][-1]
            assert r["summary"]["exit_mode"] == xm
            out[label] = round(r["summary"]["final_equity"] - capital, 2)
        return out

    # Exact reviewer golden table
    c1 = _run_4(pack_exact, 1500.0)
    assert c1 == {"A": 200.0, "B": 100.0, "C": -100.0, "D": -200.0}
    assert c1["B"] - c1["A"] == -100.0
    assert c1["C"] - c1["A"] == -300.0
    assert c1["D"] - c1["B"] - c1["C"] + c1["A"] == 0.0
    assert c1["D"] - c1["A"] == -400.0

    c2 = _run_4(pack_exact, 1000.0)
    assert c2 == {"A": 200.0, "B": 0.0, "C": -100.0, "D": 0.0}
    assert c2["B"] - c2["A"] == -200.0
    assert c2["C"] - c2["A"] == -300.0
    assert c2["D"] - c2["B"] - c2["C"] + c2["A"] == 300.0
    assert c2["D"] - c2["A"] == -200.0

    # Main Board 600001 ±10% golden table
    mb1 = _run_4(pack_mb, 1500.0)
    assert mb1 == {"A": 100.0, "B": 50.0, "C": 0.0, "D": -50.0}
    mb2 = _run_4(pack_mb, 1020.0)
    assert mb2 == {"A": 100.0, "B": 0.0, "C": 0.0, "D": 0.0}

    # Verify identical 4-cell results in Node.js site/js/backtest.js!
    js = f"""
    import {{ runBacktestFromPack }} from "./site/js/backtest.js";
    const packExact = {json.dumps(pack_exact)};
    const packMb = {json.dumps(pack_mb)};
    const cfg = {json.dumps(cfg)};
    function run4(pack, cap) {{
      const res = {{}};
      for (const [k, em, xm] of [["A","close_t","close_t"],["B","open_t1","close_t"],["C","close_t","open_t1"],["D","open_t1","open_t1"]]) {{
        const r = runBacktestFromPack(pack, {{ initialCapital: cap, entryMode: em, exitMode: xm, drawdownMode: "off", maxPositions: 1, accountCfg: cfg }});
        if (!r.ok) throw new Error(r.error);
        res[k] = Number((r.summary.final_equity - cap).toFixed(2));
      }}
      return res;
    }}
    console.log(JSON.stringify({{ c1: run4(packExact, 1500), c2: run4(packExact, 1000), mb1: run4(packMb, 1500), mb2: run4(packMb, 1020) }}));
    """
    proc = subprocess.run(["node", "--input-type=module", "-e", js], cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    js_out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert js_out["c1"] == c1
    assert js_out["c2"] == c2
    assert js_out["mb1"] == mb1
    assert js_out["mb2"] == mb2


def test_open_t1_0930_limit_up_and_limit_down_do_not_peek_afternoon_high_low() -> None:
    """09:30 open at limit-up (even if afternoon low < lu) MUST NOT fill open_t1 buy;
    09:30 open at limit-down (even if afternoon high > ld) MUST NOT fill open_t1 rollover sell at open!"""
    cfg = _zero_fee_cfg()

    # 1) Limit-up at 09:30 (prev_close=10.00 -> lu=11.00, open=11.00, afternoon drops to low=10.50!)
    pack_lu = _make_synthetic_4cell_pack(code="600001", p_d0_close=10.00, p_d1_open=11.00, p_d1_close=10.80, p_d2_close=10.80, p_d3_open=10.80, max_buy_price=11.00)
    pack_lu["bars"]["600001"][1] = [1, 11.00, 11.00, 10.50, 10.80, 10.00, 8.00, 1]
    r_lu = run_pack_backtest_simulation(
        pack_lu,
        initial_capital=1500.0,
        entry_mode="open_t1",
        exit_mode="open_t1",
        drawdown_mode="off",
        max_positions=1,
        account_cfg=cfg,
    )
    assert len(r_lu["trades"]) == 0, "Opened AT limit-up at 09:30 must NOT borrow afternoon low < lu to buy at open!"
    assert r_lu["summary"]["open_limit_blocked_count"] >= 1

    # 2) Limit-down at 09:30 on Day 3 rollover sell (Day 2 close=11.00 -> Day 3 ld=9.90; Day 3 opens at 9.90, afternoon bounces to high=10.50!)
    pack_ld = _make_synthetic_4cell_pack(code="600001", p_d0_close=10.00, p_d1_open=10.50, p_d1_close=10.80, p_d2_close=11.00, p_d3_open=9.90, max_buy_price=10.50)
    pack_ld["bars"]["600001"][3] = [3, 9.90, 10.50, 9.90, 10.40, 11.00, 12.00, 1]
    pack_ld["bars"]["600001"][4] = [4, 10.40, 10.40, 10.40, 10.40, 10.40, 12.00, 1]
    r_ld = run_pack_backtest_simulation(
        pack_ld,
        initial_capital=1500.0,
        entry_mode="close_t",
        exit_mode="open_t1",
        drawdown_mode="off",
        max_positions=1,
        account_cfg=cfg,
    )
    sells = [t for t in r_ld["trades"] if t["side"] == "SELL"]
    assert len(sells) == 1
    assert sells[0]["trade_date"] == "2026-01-09", "Day 3 opened AT limit-down 9.90 -> must NOT sell on Day 3 open by peeking afternoon high=10.50!"
    assert sells[0]["exec_price"] == 10.40
    assert r_ld["summary"]["open_limit_blocked_count"] >= 1

    # Verify identical limit-up / limit-down behavior in JS!
    js = f"""
    import {{ runBacktestFromPack }} from "./site/js/backtest.js";
    const cfg = {json.dumps(cfg)};
    const rLu = runBacktestFromPack({json.dumps(pack_lu)}, {{ initialCapital: 1500, entryMode: "open_t1", exitMode: "open_t1", drawdownMode: "off", maxPositions: 1, accountCfg: cfg }});
    const rLd = runBacktestFromPack({json.dumps(pack_ld)}, {{ initialCapital: 1500, entryMode: "close_t", exitMode: "open_t1", drawdownMode: "off", maxPositions: 1, accountCfg: cfg }});
    const sells = rLd.trades.filter(t => t.side === "SELL");
    console.log(JSON.stringify({{ luTrades: rLu.trades.length, luBlk: rLu.summary.open_limit_blocked_count, ldDate: sells[0]?.trade_date, ldPx: sells[0]?.exec_price, ldBlk: rLd.summary.open_limit_blocked_count }}));
    """
    proc = subprocess.run(["node", "--input-type=module", "-e", js], cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    js_out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert js_out["luTrades"] == 0 and js_out["luBlk"] >= 1
    assert js_out["ldDate"] == "2026-01-09" and js_out["ldPx"] == 10.40 and js_out["ldBlk"] >= 1
