"""Milestone 1 Task 1.3 & JS Parity RED->GREEN tests: monotonic sizing, 529 900/700 risk budget, T+1 buckets, order_id queue, calendar catchup."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from ashare.config import load_account_config
from ashare.engine.screener import (
    calc_single_order_size,
    resolve_effective_max_positions,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_node(js_code: str) -> dict[str, Any]:
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", js_code],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, f"Node failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_monotonic_drawdown_budget_and_15pct_boundary() -> None:
    cfg = load_account_config()
    dd_points = [0.00, 0.0499, 0.05, 0.0799, 0.08, 0.1199, 0.12, 0.1499, 0.15, 0.1501]

    for mode in ("small_cap_monotonic", "risk_budget"):
        cfg_m = json.loads(json.dumps(cfg))
        cfg_m["risk"]["sizing_mode"] = mode
        prev_single_pct = 10.0
        prev_total_pct = 10.0
        prev_cash_needed = 1e12

        for dd in dd_points:
            reg = resolve_effective_max_positions(
                base_max_positions=2,
                regime="attack",
                live_cycle_dd=dd,
                buy_paused=False,
                drawdown_mode="cooldown",
                risk_cfg=cfg_m["risk"],
            )
            assert reg["max_single_position_pct"] <= prev_single_pct + 1e-12
            assert reg["max_total_exposure_pct"] <= prev_total_pct + 1e-12
            prev_single_pct = reg["max_single_position_pct"]
            prev_total_pct = reg["max_total_exposure_pct"]

            if dd <= 0.15:
                assert reg["effective_max_positions"] >= 1, f"dd={dd} should remain active (>15% pauses)"
            else:
                assert reg["effective_max_positions"] == 0, f"dd={dd} > 15% must pause"

            sz = calc_single_order_size(
                10.00,
                remaining_cash=50000.0,
                remaining_slots=reg["effective_max_positions"],
                total_equity=50000.0,
                account_cfg=cfg_m,
                max_single_position_pct=reg["max_single_position_pct"],
                max_total_exposure_pct=reg["max_total_exposure_pct"],
                current_exposure_value=0.0,
                frozen_pending_buy_cash=0.0,
                stop_loss_price=9.50,
                max_buy_price=10.01,
                sizing_mode=mode,
            )
            used = sz["cash_needed"] if sz["eligible"] else 0.0
            assert used <= prev_cash_needed + 1e-9, f"mode={mode} dd={dd}: {used} > {prev_cash_needed}"
            prev_cash_needed = used


def test_5000_defensive_fee_cap_free5_no_65pct_breach_and_single_freeze_deduction() -> None:
    cfg = load_account_config()
    reg_def = resolve_effective_max_positions(
        base_max_positions=2,
        regime="attack",
        live_cycle_dd=0.09,
        buy_paused=False,
        drawdown_mode="cooldown",
        risk_cfg=cfg["risk"],
    )
    assert reg_def["effective_max_positions"] == 1
    assert reg_def["max_single_position_pct"] == 0.50
    assert reg_def["max_total_exposure_pct"] == 0.50

    # 1. 5,000 RMB default 5-yuan min commission at 50% cap (2,500 < 2,875 A_min) -> DEFENSIVE_FEE_CAP!
    sz_5k = calc_single_order_size(
        5.00,
        remaining_cash=5000.0,
        remaining_slots=1,
        total_equity=5000.0,
        account_cfg=cfg,
        max_single_position_pct=reg_def["max_single_position_pct"],
        max_total_exposure_pct=reg_def["max_total_exposure_pct"],
        current_exposure_value=0.0,
        frozen_pending_buy_cash=0.0,
    )
    assert sz_5k["eligible"] is False
    assert sz_5k["blocked_code"] == "DEFENSIVE_FEE_CAP"
    assert "2875" in sz_5k["reason"]

    # 2. Same 5,000 RMB with 免5 (commission_min=0) -> eligible within 2,500 RMB!
    cfg_free5 = json.loads(json.dumps(cfg))
    cfg_free5["fees"]["commission_min"] = 0.0
    sz_5k_free = calc_single_order_size(
        5.00,
        remaining_cash=5000.0,
        remaining_slots=1,
        total_equity=5000.0,
        account_cfg=cfg_free5,
        max_single_position_pct=0.50,
        max_total_exposure_pct=0.50,
        current_exposure_value=0.0,
        frozen_pending_buy_cash=0.0,
    )
    assert sz_5k_free["eligible"] is True
    assert sz_5k_free["cash_needed"] <= 2500.0 + 1e-6

    # 3. Normal 2-slot mode where 1 lot (7,000 RMB) exceeds 65% cap (6,500 RMB) -> MUST NOT breach to 100%!
    sz_breach = calc_single_order_size(
        70.00,
        remaining_cash=10000.0,
        remaining_slots=2,
        total_equity=10000.0,
        account_cfg=cfg,
        max_single_position_pct=0.65,
        max_total_exposure_pct=1.00,
        current_exposure_value=0.0,
        frozen_pending_buy_cash=0.0,
    )
    assert sz_breach["eligible"] is False

    # 4. Existing 65% holding entering 50% defensive tier -> OVER_DEFENSIVE_EXPOSURE (no silent sell!)
    sz_over = calc_single_order_size(
        10.00,
        remaining_cash=3500.0,
        remaining_slots=1,
        total_equity=10000.0,
        account_cfg=cfg,
        max_single_position_pct=0.50,
        max_total_exposure_pct=0.50,
        current_exposure_value=6500.0,
        frozen_pending_buy_cash=0.0,
    )
    assert sz_over["eligible"] is False
    assert sz_over["blocked_code"] == "OVER_DEFENSIVE_EXPOSURE"

    # 5. Frozen cash deducted ONCE: ledger_cash=10,000, frozen=4,000 -> available=6,000 (can buy 500 shares @ 10 = 5,005+)
    sz_freeze = calc_single_order_size(
        10.00,
        remaining_cash=10000.0,
        remaining_slots=1,
        total_equity=10000.0,
        account_cfg=cfg,
        max_single_position_pct=0.65,
        max_total_exposure_pct=1.00,
        current_exposure_value=0.0,
        frozen_pending_buy_cash=4000.0,
    )
    assert sz_freeze["eligible"] is True
    assert sz_freeze["available_cash"] == 6000.0
    assert sz_freeze["shares"] == 500


def test_risk_budget_529_dual_cases_900_vs_700_shares() -> None:
    """Exact reviewer verification table: 52,900 equity, 1% (529 RMB), fixed stop 9.50 (sell 9.49)."""
    cfg = load_account_config()

    # Case A: known single fill ceiling 10.01 -> 1,000 shares loses 534.95 (>529) -> MUST be 900 shares (482.45)!
    sz_a = calc_single_order_size(
        10.00,
        remaining_cash=52900.0,
        remaining_slots=2,
        total_equity=52900.0,
        account_cfg=cfg,
        max_single_position_pct=0.30,
        max_total_exposure_pct=0.80,
        current_exposure_value=0.0,
        frozen_pending_buy_cash=0.0,
        stop_loss_price=9.50,
        max_buy_price=10.01,
        sizing_mode="risk_budget",
    )
    assert sz_a["eligible"] is True
    assert sz_a["shares"] == 900
    assert sz_a["planned_loss"] == 482.45

    # Case B: pre-committed limit order with ceiling 10.15 -> 900 loses 608.45, 800 loses 541.96 -> MUST be 700 (475.46)!
    sz_b = calc_single_order_size(
        10.00,
        remaining_cash=52900.0,
        remaining_slots=2,
        total_equity=52900.0,
        account_cfg=cfg,
        max_single_position_pct=0.30,
        max_total_exposure_pct=0.80,
        current_exposure_value=0.0,
        frozen_pending_buy_cash=0.0,
        stop_loss_price=9.50,
        max_buy_price=10.15,
        sizing_mode="risk_budget",
    )
    assert sz_b["eligible"] is True
    assert sz_b["shares"] == 700
    assert sz_b["planned_loss"] == 475.46

    # Invalid stop-loss (>= max_buy_price or <= 0) rejected in risk_budget mode
    sz_bad = calc_single_order_size(
        10.00,
        remaining_cash=52900.0,
        remaining_slots=2,
        total_equity=52900.0,
        account_cfg=cfg,
        max_single_position_pct=0.30,
        max_total_exposure_pct=0.80,
        stop_loss_price=10.05,
        max_buy_price=10.01,
        sizing_mode="risk_budget",
    )
    assert sz_bad["eligible"] is False
    assert sz_bad["blocked_code"] == "INVALID_STOP_LOSS"


def test_js_order_id_queue_derived_frozen_t1_and_stop_arbitration() -> None:
    out = _run_node(
        """
        import * as eng from "./site/js/engine.js";
        let acc = eng.initLocalAccount(50000, "2026-12-25", "2026-12-25");
        // Yesterday 300 shares holding
        acc = eng.applyManualBuy(acc, { code: "600519", name: "茅台", shares: 300, price: 10.00, buyDate: "2026-12-25", stopLoss: 9.50 }, eng.DEFAULT_ACCOUNT_CFG.fees);
        acc = eng.unlockPositionsForTradingDay(acc, "2026-12-28");
        const beforeSellable = acc.positions[0].sellableShares;
        const beforeLocked = acc.positions[0].lockedTodayShares;

        // Add 2 separate 100-share SELL pending orders on same day & stock
        acc = eng.queuePendingOrder(acc, { orderId: "2026-12-28:SELL:600519:O01", tradeDate: "2026-12-28", side: "SELL", code: "600519", shares: 100, refPrice: 10.20, confirmedAtBj: "12:54:00", signalVisibleTimeBj: "11:36:00", sourceSlot: "midday" });
        acc = eng.queuePendingOrder(acc, { orderId: "2026-12-28:SELL:600519:O02", tradeDate: "2026-12-28", side: "SELL", code: "600519", shares: 100, refPrice: 10.30, confirmedAtBj: "14:32:00", signalVisibleTimeBj: "14:31:00", sourceSlot: "close_decision" });
        // Duplicate same orderId MUST be idempotent
        acc = eng.queuePendingOrder(acc, { orderId: "2026-12-28:SELL:600519:O02", tradeDate: "2026-12-28", side: "SELL", code: "600519", shares: 100, refPrice: 10.30, confirmedAtBj: "14:32:00", signalVisibleTimeBj: "14:31:00", sourceSlot: "close_decision" });

        const queuedCnt = acc.pendingOrders.length;
        const frozenBoth = eng.getFrozenSellShares(acc, "600519");

        // Cancel O01 -> frozen drops to 100
        acc = eng.cancelPendingOrder(acc, "2026-12-28:SELL:600519:O01");
        const frozenAfterCancel = eng.getFrozenSellShares(acc, "600519");

        // T+1 mixed bucket test: add 100 shares today -> total 400, sellable still 300, locked 100
        acc = eng.applyManualBuy(acc, { code: "600519", name: "茅台", shares: 100, price: 10.10, buyDate: "2026-12-28", stopLoss: 9.50 }, eng.DEFAULT_ACCOUNT_CFG.fees);
        const mixedShares = acc.positions[0].shares;
        const mixedSellable = acc.positions[0].sellableShares;
        const mixedLocked = acc.positions[0].lockedTodayShares;
        let t1OverSellErr = "";
        try {
          eng.queuePendingOrder(acc, { orderId: "2026-12-28:SELL:600519:O03", tradeDate: "2026-12-28", side: "SELL", code: "600519", shares: 300, refPrice: 10.30, confirmedAtBj: "14:35:00" });
        } catch (e) {
          t1OverSellErr = e.message;
        }

        // JS sizing parity check on 52,900 -> 900 (10.01) & 700 (10.15) and 5,000 fee cap
        const jsSz900 = eng.calcSingleOrderSize(10.00, { remainingCash: 52900, remainingSlots: 2, totalEquity: 52900, accountCfg: eng.DEFAULT_ACCOUNT_CFG, maxSinglePositionPct: 0.30, maxTotalExposurePct: 0.80, stopLossPrice: 9.50, maxBuyPrice: 10.01, sizingMode: "risk_budget" });
        const jsSz700 = eng.calcSingleOrderSize(10.00, { remainingCash: 52900, remainingSlots: 2, totalEquity: 52900, accountCfg: eng.DEFAULT_ACCOUNT_CFG, maxSinglePositionPct: 0.30, maxTotalExposurePct: 0.80, stopLossPrice: 9.50, maxBuyPrice: 10.15, sizingMode: "risk_budget" });
        const jsSz5k = eng.calcSingleOrderSize(5.00, { remainingCash: 5000, remainingSlots: 1, totalEquity: 5000, accountCfg: eng.DEFAULT_ACCOUNT_CFG, maxSinglePositionPct: 0.50, maxTotalExposurePct: 0.50 });

        // Independent calendar catchup missing D2 pauses at D1!
        const accC = eng.initLocalAccount(10000, "2026-12-24", "2026-12-24");
        const rep = eng.replayMissedEodDays(
          accC,
          [
            { trade_date: "2026-12-25", eod_settlement: { quotes_by_code: {}, zt_codes: [], benchmark_closes: { "000001": 3500 }, batch_id: "B1" } },
            { trade_date: "2026-12-29", eod_settlement: { quotes_by_code: {}, zt_codes: [], benchmark_closes: { "000001": 3510 }, batch_id: "B3" } },
          ],
          { feesCfg: eng.DEFAULT_ACCOUNT_CFG.fees, tradingCalendar: ["2026-12-24", "2026-12-25", "2026-12-28", "2026-12-29"] }
        );

        console.log(JSON.stringify({
          beforeSellable, beforeLocked, queuedCnt, frozenBoth, frozenAfterCancel,
          mixedShares, mixedSellable, mixedLocked, t1OverSellErr,
          jsSz900, jsSz700, jsSz5k,
          repSettled: rep.settledDates,
          repBlocked: rep.blockedDate,
          repReason: rep.blockedReason,
          repLastSettled: rep.account.lastSettledDate,
        }));
        """
    )
    assert out["beforeSellable"] == 300
    assert out["beforeLocked"] == 0
    assert out["queuedCnt"] == 2
    assert out["frozenBoth"] == 200
    assert out["frozenAfterCancel"] == 100
    assert out["mixedShares"] == 400
    assert out["mixedSellable"] == 300
    assert out["mixedLocked"] == 100
    assert out["t1OverSellErr"] != ""
    assert out["jsSz900"]["shares"] == 900
    assert out["jsSz900"]["planned_loss"] == 482.45
    assert out["jsSz700"]["shares"] == 700
    assert out["jsSz700"]["planned_loss"] == 475.46
    assert out["jsSz5k"]["eligible"] is False
    assert out["jsSz5k"]["blocked_code"] == "DEFENSIVE_FEE_CAP"
    assert out["repSettled"] == ["2026-12-25"]
    assert out["repBlocked"] == "2026-12-28"
    assert out["repReason"] == "MISSING_HISTORY_DAY"
    assert out["repLastSettled"] == "2026-12-25"


def test_js_m1_path_a_b_late_confirm_144059_and_stop_sell_arbitration() -> None:
    """JS settleLocalAccountDay: Path A/B, 14:40:59 -> 14:42 fill, 2x100 sells + stop arbitration <= 300, no MA5 void."""
    out = _run_node(
        """
        import * as eng from "./site/js/engine.js";

        function makeDayBars(basePx, overrides = {}) {
          const bars = [];
          const push = (h) => {
            const ov = overrides[h];
            if (ov) bars.push([h, ov[0], ov[1], ov[2], ov[3], ov[4]]);
            else bars.push([h, basePx, basePx, basePx, basePx, 500]);
          };
          push("0930");
          for (let m = 9 * 60 + 31; m <= 11 * 60 + 30; m++) push(`${String(Math.floor(m/60)).padStart(2,"0")}${String(m%60).padStart(2,"0")}`);
          for (let m = 13 * 60 + 1; m <= 14 * 60 + 57; m++) push(`${String(Math.floor(m/60)).padStart(2,"0")}${String(m%60).padStart(2,"0")}`);
          push("1458"); push("1459"); push("1500");
          return bars;
        }

        // 1. Path A (10:20 stop_loss) vs Path B (13:01 midday sell)
        const common = {
          "0930": [10.00, 10.00, 10.00, 10.00, 500],
          "1301": [10.20, 10.20, 10.20, 10.20, 500],
          "1430": [10.20, 10.20, 10.20, 10.20, 500],
          "1500": [10.20, 10.20, 10.20, 10.20, 500],
        };
        const barsA = makeDayBars(10.10, { ...common, "1020": [9.60, 9.60, 9.40, 9.45, 500], "1340": [10.40, 10.40, 10.35, 10.38, 500] });
        const barsB = makeDayBars(10.10, { ...common, "1020": [10.40, 10.40, 10.35, 10.38, 500], "1340": [9.60, 9.60, 9.40, 9.45, 500] });

        function runPath(m1Bars) {
          let acc = eng.initLocalAccount(50000, "2026-12-25", "2026-12-25");
          acc = eng.applyManualBuy(acc, { code: "600519", name: "茅台", shares: 300, price: 10.00, buyDate: "2026-12-25", stopLoss: 9.50 }, eng.DEFAULT_ACCOUNT_CFG.fees);
          acc = eng.unlockPositionsForTradingDay(acc, "2026-12-28");
          // Two 100-share pending sell orders (total 200 <= 300)
          acc = eng.queuePendingOrder(acc, { orderId: "2026-12-28:SELL:600519:O01", tradeDate: "2026-12-28", side: "SELL", code: "600519", shares: 100, refPrice: 10.20, sourceSlot: "midday", signalVisibleTimeBj: "11:36:00", confirmedAtBj: "12:54:00" });
          acc = eng.queuePendingOrder(acc, { orderId: "2026-12-28:SELL:600519:O02", tradeDate: "2026-12-28", side: "SELL", code: "600519", shares: 100, refPrice: 10.20, sourceSlot: "midday", signalVisibleTimeBj: "11:36:00", confirmedAtBj: "12:54:00" });
          const res = eng.settleLocalAccountDay(
            acc,
            {
              quotes_by_code: {
                "600519": { open: 10.00, high: 10.40, low: 9.40, close: 10.20, prev_close: 10.00, limit_down: 9.00, limit_up: 11.00, m1_bars: m1Bars },
              },
              zt_codes: [],
              benchmark_closes: { "000001": 3500 },
            },
            { tradeDate: "2026-12-28", feesCfg: eng.DEFAULT_ACCOUNT_CFG.fees }
          );
          const sells = res.account.trades.filter(t => t.side === "SELL" && t.tradeDate === "2026-12-28");
          return {
            sellsCount: sells.length,
            totalSoldShares: sells.reduce((a, t) => a + t.shares, 0),
            firstTrigger: sells[sells.length - 1]?.triggerSource,
            firstTime: sells[sells.length - 1]?.execTimeBj,
            remPositions: res.account.positions.length,
          };
        }

        const rA = runPath(barsA);
        const rB = runPath(barsB);

        // 2. Late personal confirm 14:40:59 MUST fill at 14:42 (10.25), NEVER 14:35 (10.00), and NOT void when 15:00 < MA5!
        const barsBuy = makeDayBars(10.00, {
          "1435": [10.00, 10.01, 9.99, 10.00, 500],
          "1441": [10.10, 10.12, 10.08, 10.10, 500],
          "1442": [10.25, 10.26, 10.24, 10.25, 500],
          "1500": [9.70, 9.70, 9.70, 9.70, 500],
        });
        let accB = eng.initLocalAccount(50000, "2026-12-25", "2026-12-25");
        accB = eng.queuePendingOrder(accB, {
          orderId: "2026-12-28:BUY:600036:O01",
          tradeDate: "2026-12-28",
          side: "BUY",
          code: "600036",
          name: "招行",
          shares: 500,
          refPrice: 10.00,
          maxBuyPrice: 10.50,
          ma5: 9.90,
          stopLoss: 9.50,
          sourceSlot: "close_decision",
          signalVisibleTimeBj: "14:33:00",
          confirmedAtBj: "14:40:59",
        });
        const resBuy = eng.settleLocalAccountDay(
          accB,
          {
            quotes_by_code: {
              "600036": { open: 10.00, high: 10.26, low: 9.70, close: 9.70, prev_close: 10.00, limit_down: 9.00, limit_up: 11.00, m1_bars: barsBuy },
            },
            zt_codes: [],
            benchmark_closes: { "000001": 3500 },
          },
          { tradeDate: "2026-12-28", feesCfg: eng.DEFAULT_ACCOUNT_CFG.fees }
        );
        const buyT = resBuy.account.trades.find(t => t.side === "BUY");
        const navPt = resBuy.account.navHistory[resBuy.account.navHistory.length - 1];

        console.log(JSON.stringify({
          rA, rB,
          buyExecTime: buyT?.execTimeBj,
          buyExecPrice: buyT?.execPrice,
          buyPricingBasis: buyT?.pricingBasis,
          buyPosCnt: resBuy.account.positions.length,
          exposurePct: navPt?.exposure_pct,
        }));
        """
    )
    # Path A: 10:20 stop_loss triggers first, cancels conflicting 2x100 sells, total sold strictly === 300 (NOT 500)!
    assert out["rA"]["totalSoldShares"] == 300
    assert out["rA"]["firstTrigger"] == "stop_loss"
    assert out["rA"]["firstTime"] == "10:20:00"
    assert out["rA"]["remPositions"] == 0

    # Path B: 13:01 sells 2x100=200 via midday orders, THEN 13:40 stop_loss sells remaining 100 -> total strictly === 300!
    assert out["rB"]["totalSoldShares"] == 300
    assert out["rB"]["firstTrigger"] == "midday"
    assert out["rB"]["firstTime"] == "13:01:00"
    assert out["rB"]["remPositions"] == 0

    # Late confirm 14:40:59 -> fills at 14:42:00 (10.25 * 1.001 = 10.26), NOT voided when 15:00 drops to 9.70 < ma5=9.90!
    assert out["buyPosCnt"] == 1
    assert out["buyExecTime"] == "14:42:00"
    assert out["buyExecPrice"] == 10.26
    assert out["buyPricingBasis"] == "minute_sim"
    assert out["exposurePct"] > 0

