"""Cross-language Python <-> JavaScript parity tests for site/js/engine.js and site/js/storage.js."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from ashare.config import load_account_config
from ashare.engine.screener import (
    calc_buy_fee,
    calc_min_economic_amount,
    calc_sell_fee,
    calc_single_order_size,
    roundtrip_fee_pct,
)
from ashare.sources.market import round_half_up

REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_JS_URL = (REPO_ROOT / "site" / "js" / "engine.js").resolve().as_uri()
STORAGE_JS_URL = (REPO_ROOT / "site" / "js" / "storage.js").resolve().as_uri()


def _run_node(script: str, payload: dict[str, Any]) -> Any:
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        input=json.dumps(payload, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=15,
    )
    if proc.returncode != 0:
        raise AssertionError(f"Node execution failed (rc={proc.returncode}):\nSTDERR:\n{proc.stderr}\nSTDOUT:\n{proc.stdout}")
    return json.loads(proc.stdout.strip())


def test_rounding_fees_and_min_economic_amount_parity_including_free5() -> None:
    account_cfg = load_account_config()
    fees_default = account_cfg["fees"]
    fees_free5 = dict(fees_default, commission_min=0.0)

    round_samples = [10.005, 2.675, 10.125, 9.995, 100.004, 15.555]
    gross_samples = [1000.0, 2874.0, 2875.0, 5000.0, 10000.0, 50000.0]

    js_out = _run_node(
        f"""
        import * as eng from {json.dumps(ENGINE_JS_URL)};
        const input = JSON.parse(await new Response(process.stdin).text());
        const out = {{
          rounded: input.round_samples.map(v => eng.roundHalfUp(v, 2)),
          a_min_default: eng.calcMinEconomicAmount(input.fees_default),
          a_min_free5: eng.calcMinEconomicAmount(input.fees_free5),
          buy_fees: input.gross_samples.map(g => eng.calcBuyFee(g, input.fees_default)),
          sell_fees: input.gross_samples.map(g => eng.calcSellFee(g, input.fees_default)),
          rt_pcts: input.gross_samples.map(g => eng.roundtripFeePct(g, input.fees_default)),
        }};
        console.log(JSON.stringify(out));
        """,
        {
            "round_samples": round_samples,
            "gross_samples": gross_samples,
            "fees_default": fees_default,
            "fees_free5": fees_free5,
        },
    )

    assert js_out["rounded"] == [round_half_up(v, 2) for v in round_samples]
    assert js_out["a_min_default"] == calc_min_economic_amount(fees_default) == 2875
    # Review Focus #2: commission_min=0 must return 1 cleanly (never infinite loop)
    assert js_out["a_min_free5"] == 1

    for idx, g in enumerate(gross_samples):
        assert js_out["buy_fees"][idx] == calc_buy_fee(g, fees_default)
        assert js_out["sell_fees"][idx] == calc_sell_fee(g, fees_default)
        assert js_out["rt_pcts"][idx] == pytest.approx(roundtrip_fee_pct(g, fees_default), abs=1e-12)


@pytest.mark.parametrize("capital", [2000.0, 5000.0, 10000.0, 50000.0, 100000.0])
def test_dynamic_sizing_parity_across_capitals_and_affordability_first_top5(capital: float) -> None:
    account_cfg = load_account_config()
    prices = [8.50, 12.35, 25.60, 48.90, 150.00]
    py_results = [
        calc_single_order_size(
            p,
            remaining_cash=capital,
            remaining_slots=2,
            total_equity=capital,
            account_cfg=account_cfg,
        )
        for p in prices
    ]

    # Build 15 candidates: #1-#3 expensive (80元/股 -> 8000+/手), #4-#9 affordable (10元/股)
    cands_15 = []
    for i in range(15):
        px = 80.0 if i < 3 else 10.0
        cands_15.append(
            {
                "code": f"600{100 + i:03d}",
                "name": f"标的{i + 1}",
                "board_code": f"BK{i}",
                "board_name": f"板块{i}",
                "board_stage": "走强",
                "score": 95.0 - i,
                "ma5": px * 0.98,
                "price": px,
                "ref_price": px,
                "prev_close": px * 0.97,
                "limit_down": round_half_up(px * 0.97 * 0.9, 2),
                "limit_up": round_half_up(px * 0.97 * 1.1, 2),
                "headroom_to_limit": 0.06,
                "max_buy_price": round_half_up(px * 1.015, 2),
                "stop_loss": round_half_up(px * 0.95, 2),
                "take_profit": round_half_up(px * 1.08, 2),
                "abandon_rule": "破5日线放弃",
                "reason": "走强板块",
                "qualifies_public_rules": i >= 8,  # Only ranks #9+ qualify under rules to prove Top-5 affordable cap!
                "rule_block_reasons": [] if i >= 8 else ["测试屏蔽"],
            }
        )

    js_out = _run_node(
        f"""
        import * as eng from {json.dumps(ENGINE_JS_URL)};
        const input = JSON.parse(await new Response(process.stdin).text());
        const sizing = input.prices.map(p => eng.calcSingleOrderSize(p, {{
          remainingCash: input.capital,
          remainingSlots: 2,
          totalEquity: input.capital,
          accountCfg: input.account_cfg,
        }}));
        const acct = eng.initLocalAccount(input.capital, "2026-12-25");
        const ev = eng.evaluateUserSignals({{
          slot: "close_decision",
          latestData: {{
            slot: "close_decision",
            target_trade_date: "2026-12-25",
            sentiment: {{ score: 68 }},
            candidates: input.cands_15,
            decision_gates: {{ sentiment_ok: true, buy_cutoff_hit: false, sell_cutoff_hit: false, blocked_reasons: [] }},
          }},
          trackedQuotes: {{ quotes_by_code: {{}}, boards_by_code: {{}} }},
          localAccount: acct,
          userSettings: {{
            benchmark: "000001",
            commissionRate: 0.0005,
            commissionMin: 5.0,
            maxPositions: 2,
          }},
          accountDefaults: input.account_cfg,
        }});
        console.log(JSON.stringify({{ sizing, ev }}));
        """,
        {"capital": capital, "prices": prices, "account_cfg": account_cfg, "cands_15": cands_15},
    )

    for py_r, js_r in zip(py_results, js_out["sizing"]):
        assert js_r["eligible"] == py_r["eligible"]
        assert js_r["shares"] == py_r["shares"]
        assert js_r["cash_needed"] == pytest.approx(py_r.get("cash_needed", 0.0), abs=1e-6)
        assert js_r["consolidated"] == py_r.get("consolidated", False)
        assert js_r["high_fee_warning"] == py_r.get("high_fee_warning", False)

    # For capital=5000: #1-#3 (80元) are unaffordable & stripped first -> affordable Top 5 are indices 3..7 (#4..#8),
    # so index 8 (#9, 600108) is OUTSIDE the Top 5 affordable pool -> 0 BUY signals!
    if capital == 5000.0:
        assert js_out["ev"]["buySignals"] == []
        assert len(js_out["ev"]["affordableTop5"]) == 5
        assert js_out["ev"]["affordableTop5"][0]["code"] == "600103"


def test_multiday_replay_error_gap_day_untracked_vs_suspended_and_validation() -> None:
    account_cfg = load_account_config()

    js_out = _run_node(
        f"""
        import * as eng from {json.dumps(ENGINE_JS_URL)};
        import * as st from {json.dumps(STORAGE_JS_URL)};
        const input = JSON.parse(await new Response(process.stdin).text());

        // 1. Review Focus #5: invalid capital inputs rejected cleanly
        const invalidChecks = ["", "0", "-100", "NaN", "abc", "Infinity", null].map(v => eng.validateCapitalInput(v).ok);
        const validCheck = eng.validateCapitalInput("10000");

        // 2. Review Focus #1: malformed JSON backup rejected without mutating existing storage
        const mem = new Map();
        const mockStorage = {{
          getItem: k => mem.has(k) ? mem.get(k) : null,
          setItem: (k, v) => mem.set(k, String(v)),
          removeItem: k => mem.delete(k),
        }};
        const initAcct = eng.initLocalAccount(20000, "2026-12-22");
        st.saveLocalAccount(mockStorage, initAcct);
        const badBackup = st.parseAndValidateBackupJson("{{not-valid-json");
        const badSchema = st.parseAndValidateBackupJson(JSON.stringify({{ foo: "bar" }}));
        const stillIntact = st.loadLocalAccount(mockStorage);

        // 3. Multi-day replay across T+1 (ex-div + stop-loss), T+2 (error gap day: eod_settlement=null), T+3 (confirmed buy + suspended vs untracked)
        let acct = eng.initLocalAccount(30000, "2026-12-22");
        acct = eng.applyManualBuy(acct, {{
          code: "600100", name: "止损分红股", boardCode: "BK1", boardName: "半导体",
          shares: 500, price: 10.00, buyDate: "2026-12-22", stopLoss: 9.50, takeProfit: 10.80
        }}, input.fees);
        acct = eng.applyManualBuy(acct, {{
          code: "600777", name: "停牌股", boardCode: "BK2", boardName: "电力",
          shares: 500, price: 10.00, buyDate: "2026-12-22", stopLoss: 9.50, takeProfit: 10.80
        }}, input.fees);
        acct = eng.applyManualBuy(acct, {{
          code: "600999", name: "自选外部股", boardCode: "", boardName: "",
          shares: 200, price: 10.00, buyDate: "2026-12-22", stopLoss: 9.50, takeProfit: 10.80
        }}, input.fees);
        acct.lastSettledDate = "2026-12-22";

        const historyDays = [
          {{
            trade_date: "2026-12-23",
            eod_settlement: {{
              trade_date: "2026-12-23",
              quotes_by_code: {{
                "600100": {{ open: 9.60, high: 9.70, low: 9.40, close: 9.55, prev_close: 10.00, limit_down: 9.00, limit_up: 11.00, suspended: false, corporate_actions: [] }},
                "600777": {{ open: 0, high: 0, low: 0, close: 10.00, prev_close: 10.00, limit_down: 0, limit_up: 0, suspended: true, corporate_actions: [] }},
              }},
              zt_codes: [],
              boards_by_code: {{}},
              benchmark_closes: {{ "000001": 3400, "000300": 4000, "399001": 11000, "399006": 2200, "000688": 1000 }},
              benchmark_prev_closes: {{ "000001": 3390, "000300": 3990, "399001": 10950, "399006": 2190, "000688": 995 }},
            }},
          }},
          {{
            // Review Focus #4: error day with null eod_settlement MUST be skipped cleanly!
            trade_date: "2026-12-24",
            eod_settlement: null,
          }},
          {{
            trade_date: "2026-12-25",
            eod_settlement: {{
              trade_date: "2026-12-25",
              quotes_by_code: {{
                "600777": {{ open: 0, high: 0, low: 0, close: 10.00, prev_close: 10.00, limit_down: 0, limit_up: 0, suspended: true, corporate_actions: [] }},
              }},
              zt_codes: [],
              boards_by_code: {{}},
              benchmark_closes: {{ "000001": 3420, "000300": 4020, "399001": 11050, "399006": 2210, "000688": 1010 }},
              benchmark_prev_closes: {{ "000001": 3400, "000300": 4000, "399001": 11000, "399006": 2200, "000688": 1000 }},
            }},
          }},
        ];

        const replayed = eng.replayMissedEodDays(acct, historyDays, {{
          feesCfg: input.fees,
          maxPositions: 2,
          maxDrawdownPausePct: 0.15,
        }});
        console.log(JSON.stringify({{
          invalidChecks,
          validCheck,
          badBackupOk: badBackup.ok,
          badSchemaOk: badSchema.ok,
          stillIntactCash: stillIntact.cash,
          settledDates: replayed.settledDates,
          positions: replayed.account.positions,
          tradesCount: replayed.account.trades.length,
        }}));
        """,
        {"fees": account_cfg["fees"]},
    )

    assert js_out["invalidChecks"] == [False] * 7
    assert js_out["validCheck"]["ok"] is True and js_out["validCheck"]["value"] == 10000.0
    assert js_out["badBackupOk"] is False
    assert js_out["badSchemaOk"] is False
    assert js_out["stillIntactCash"] == 20000.0
    # T+2 (12-24 error gap) skipped cleanly; T+1 (12-23) and T+3 (12-25) settled in order!
    assert js_out["settledDates"] == ["2026-12-23", "2026-12-25"]
    pos_by_code = {p["code"]: p for p in js_out["positions"]}
    assert "600100" not in pos_by_code  # Auto stop-loss sold on 12-23
    assert pos_by_code["600777"]["trackingStatus"] == "suspended"
    assert pos_by_code["600999"]["trackingStatus"] == "manual_required"


def test_review_fixes_day1_same_day_settlement_capital_edit_storage_and_post_close() -> None:
    account_cfg = load_account_config()
    js_out = _run_node(
        f"""
        import * as eng from {json.dumps(ENGINE_JS_URL)};
        import * as st from {json.dumps(STORAGE_JS_URL)};
        const input = JSON.parse(await new Response(process.stdin).text());

        // Fix #1: Day-1 init before 20:30 uses lastSettledDate="" (latest already-settled date) so same-day 20:30 settles pendingOrder!
        let day1 = eng.initLocalAccount(20000, "2026-12-25", "");
        day1 = eng.queuePendingOrder(day1, {{
          tradeDate: "2026-12-25", side: "BUY", code: "600501", name: "首日股",
          boardCode: "BK1", boardName: "半导体", score: 85, ma5: 10.0,
          shares: 500, refPrice: 10.50, maxBuyPrice: 10.70, stopLoss: 9.98, takeProfit: 11.34, reason: "测试"
        }});
        const repDay1 = eng.replayMissedEodDays(day1, [{{
          trade_date: "2026-12-25",
          eod_settlement: {{
            trade_date: "2026-12-25",
            quotes_by_code: {{ "600501": {{ open: 10.4, high: 10.6, low: 10.3, close: 10.55, prev_close: 10.2, limit_down: 9.18, limit_up: 11.22, suspended: false, corporate_actions: [] }} }},
            zt_codes: [], boards_by_code: {{}},
            benchmark_closes: {{ "000001": 3400, "000300": 4000, "399001": 11000, "399006": 2200, "000688": 1000 }},
            benchmark_prev_closes: {{ "000001": 3390, "000300": 3990, "399001": 10950, "399006": 2190, "000688": 995 }},
          }},
        }}], {{ feesCfg: input.fees, maxPositions: 2, maxDrawdownPausePct: 0.15 }});

        // Fix #2: applyDeposit / applyWithdraw keep netContributedCapital synced so repeated capital edits never double-deposit
        let capAcct = eng.initLocalAccount(10000, "2026-12-25", "");
        capAcct = eng.applyDeposit(capAcct, 10000, "2026-12-25", "追加");
        const capAfterDeposit = capAcct.initialCapital;
        capAcct = eng.applyWithdraw(capAcct, 3000, "2026-12-25", "转出");
        const capAfterWithdraw = capAcct.initialCapital;

        // Fix #3: strict storage validation rejects boolean/empty/null numerics, incomplete positions, and normalizes missing fields & bad settings
        const boolReject = st.isValidLocalAccount({{ initialCapital: true, cash: "", totalSharesUnits: 100, positions: [] }});
        const nullReject = st.isValidLocalAccount({{ initialCapital: 10000, cash: null, totalSharesUnits: 10000, positions: [] }});
        const badPosReject = st.isValidLocalAccount({{ initialCapital: 10000, cash: 5000, totalSharesUnits: 10000, positions: [{{ code: "600501", shares: 100 }}] }});
        const normBackup = st.parseAndValidateBackupJson(JSON.stringify({{
          app: "ashare-open-source-pwa",
          settings: {{ benchmark: "BAD", commissionRate: -1, commissionMin: -5, maxPositions: 99 }},
          account: {{
            initialCapital: 10000, cash: 10000, totalSharesUnits: 10000,
            positions: []
          }}
        }}));

        // Fix #7: viewing 14:30 card AFTER 20:30 settled (trackedQuotes.is_closed && latest_eod_date >= target_trade_date) MUST force postCutoffMode=true
        const evPostClose = eng.evaluateUserSignals({{
          slot: "close_decision",
          latestData: {{
            slot: "close_decision",
            target_trade_date: "2026-12-25",
            sentiment: {{ score: 68 }},
            candidates: [],
            decision_gates: {{ sentiment_ok: true, buy_cutoff_hit: false, sell_cutoff_hit: false, blocked_reasons: [] }},
          }},
          trackedQuotes: {{ is_closed: true, latest_eod_date: "2026-12-25", quotes_by_code: {{}}, boards_by_code: {{}} }},
          localAccount: repDay1.account,
          userSettings: {{ benchmark: "000001", commissionRate: 0.0005, commissionMin: 5.0, maxPositions: 2 }},
        }});

        console.log(JSON.stringify({{
          day1SettledDates: repDay1.settledDates,
          day1PosCount: repDay1.account.positions.length,
          capAfterDeposit,
          capAfterWithdraw,
          boolReject,
          nullReject,
          badPosReject,
          normBackupOk: normBackup.ok,
          normBackupBench: normBackup.settings?.benchmark,
          normBackupRate: normBackup.settings?.commissionRate,
          normBackupMin: normBackup.settings?.commissionMin,
          normBackupMaxPos: normBackup.settings?.maxPositions,
          normBackupHasBase: Boolean(normBackup.account && typeof normBackup.account.benchmarkBaseCloses === "object"),
          evPostCloseMode: evPostClose.postCutoffMode,
        }}));
        """,
        {"fees": account_cfg["fees"]},
    )

    assert js_out["day1SettledDates"] == ["2026-12-25"]
    assert js_out["day1PosCount"] == 1
    assert js_out["capAfterDeposit"] == 20000.0
    assert js_out["capAfterWithdraw"] == 17000.0
    assert js_out["boolReject"] is False
    assert js_out["nullReject"] is False
    assert js_out["badPosReject"] is False
    assert js_out["normBackupOk"] is True
    assert js_out["normBackupBench"] == "000001"
    assert js_out["normBackupRate"] == 0.0005
    assert js_out["normBackupMin"] == 5.0
    assert js_out["normBackupMaxPos"] == 2
    assert js_out["normBackupHasBase"] is True
    assert js_out["evPostCloseMode"] is True


def test_midday_js_parity_toggle_anti_washout_pending_deduction_and_no_lookahead() -> None:
    account_cfg = load_account_config()
    py_size = calc_single_order_size(
        10.50,
        remaining_cash=20000.0,
        remaining_slots=2,
        total_equity=20000.0,
        account_cfg=account_cfg,
    )

    js_out = _run_node(
        f"""
        import * as eng from {json.dumps(ENGINE_JS_URL)};
        import * as st from {json.dumps(STORAGE_JS_URL)};
        const input = JSON.parse(await new Response(process.stdin).text());

        const defaultMidday = st.DEFAULT_USER_SETTINGS.enableMiddayTrading;
        const offSettings = st.sanitizeSettings({{ enableMiddayTrading: false }});

        const midCands = [
          {{
            code: "600501", name: "午盘龙A", board_code: "BK1", board_name: "半导体",
            board_stage: "走强", score: 86, ma5: 10.20, price: 10.50, ref_price: 10.50,
            prev_close: 10.00, pct_chg: 5.0, max_buy_price: 10.66, stop_loss: 10.08,
            take_profit: 11.34, abandon_rule: "13:00超上限放弃", reason: "半导体走强",
            qualifies_public_rules: true, rule_block_reasons: [],
            micro_tag: "站稳均价线/光头强承接",
            microstructure: {{ vwap: 10.35, vwap_dev: 0.0145, pullback_from_high: 0.005, close_loc: 0.90 }},
          }},
          {{
            code: "600502", name: "午盘龙B", board_code: "BK2", board_name: "电力",
            board_stage: "刚启动", score: 82, ma5: 10.10, price: 10.40, ref_price: 10.40,
            prev_close: 10.00, pct_chg: 4.0, max_buy_price: 10.56, stop_loss: 9.99,
            take_profit: 11.23, abandon_rule: "13:00超上限放弃", reason: "电力启动",
            qualifies_public_rules: true, rule_block_reasons: [],
            micro_tag: "站稳均价线/早盘承接稳",
            microstructure: {{ vwap: 10.28, vwap_dev: 0.0117, pullback_from_high: 0.010, close_loc: 0.80 }},
          }},
        ];

        // 1. Midday ON -> full-position buys BOTH distinct-board stocks matching Python sizing
        let acct = eng.initLocalAccount(20000, "2026-12-25", "");
        const evMidOn = eng.evaluateUserSignals({{
          slot: "midday",
          latestData: {{
            slot: "midday",
            target_trade_date: "2026-12-25",
            sentiment: {{ score: 68 }},
            candidates: midCands,
            decision_gates: {{ market_ok: true, sentiment_ok: true, zb_rate_ok: true, vol_ratio_ok: true, buy_cutoff_hit: false, sell_cutoff_hit: false, blocked_reasons: [] }},
          }},
          trackedQuotes: {{ is_closed: false, quotes_by_code: {{}}, boards_by_code: {{}} }},
          localAccount: acct,
          userSettings: {{ ...st.DEFAULT_USER_SETTINGS }},
          accountDefaults: input.account_cfg,
        }});

        // 2. Midday OFF -> blocked cleanly
        const evMidOff = eng.evaluateUserSignals({{
          slot: "midday",
          latestData: {{
            slot: "midday",
            target_trade_date: "2026-12-25",
            sentiment: {{ score: 68 }},
            candidates: midCands,
            decision_gates: {{ market_ok: true, sentiment_ok: true, buy_cutoff_hit: false, sell_cutoff_hit: false, blocked_reasons: [] }},
          }},
          trackedQuotes: {{ is_closed: false, quotes_by_code: {{}}, boards_by_code: {{}} }},
          localAccount: acct,
          userSettings: offSettings,
          accountDefaults: input.account_cfg,
        }});

        // 3. Anti-washout midday sell check on 2 old holdings in retreating board BK1
        let acctSell = eng.initLocalAccount(20000, "2026-12-24", "2026-12-24");
        acctSell = eng.applyManualBuy(acctSell, {{ code: "600101", name: "逆势老仓", boardCode: "BK1", boardName: "半导体", shares: 300, price: 10.0, buyDate: "2026-12-24", stopLoss: 9.4, takeProfit: 10.8 }}, input.account_cfg.fees);
        acctSell = eng.applyManualBuy(acctSell, {{ code: "600102", name: "走弱老仓", boardCode: "BK1", boardName: "半导体", shares: 300, price: 10.0, buyDate: "2026-12-24", stopLoss: 9.4, takeProfit: 10.8 }}, input.account_cfg.fees);
        const evMidSell = eng.evaluateUserSignals({{
          slot: "midday",
          latestData: {{
            slot: "midday",
            target_trade_date: "2026-12-25",
            sentiment: {{ score: 50 }},
            candidates: [],
            decision_gates: {{ market_ok: false, sentiment_ok: false, buy_cutoff_hit: false, sell_cutoff_hit: false, blocked_reasons: ["情绪不足"] }},
          }},
          trackedQuotes: {{
            is_closed: false,
            quotes_by_code: {{
              "600101": {{ price: 10.25, pct_chg: 2.5, vwap: 10.15, suspended: false }},
              "600102": {{ price: 9.85, pct_chg: -1.5, vwap: 9.95, suspended: false }},
            }},
            boards_by_code: {{ BK1: {{ board_name: "半导体", stage: "退潮", in_top20: true, excess_pct: -1.2 }} }},
          }},
          localAccount: acctSell,
          userSettings: {{ ...st.DEFAULT_USER_SETTINGS }},
          accountDefaults: input.account_cfg,
        }});

        // 4. Queue 1 midday pending BUY (600501 on BK1) -> 14:30 MUST deduct slot/cash/board and buy ONLY 600502 (BK2)
        acct = eng.queuePendingOrder(acct, {{
          tradeDate: "2026-12-25", sourceSlot: "midday", side: "BUY",
          code: "600501", name: "午盘龙A", boardCode: "BK1", boardName: "半导体",
          score: 86, ma5: 10.20, shares: evMidOn.buySignals[0].shares,
          refPrice: 10.50, maxBuyPrice: 10.66, stopLoss: 10.08, takeProfit: 11.34, reason: "午盘买入",
        }});
        const evClsAfterMid = eng.evaluateUserSignals({{
          slot: "close_decision",
          latestData: {{
            slot: "close_decision",
            target_trade_date: "2026-12-25",
            sentiment: {{ score: 66 }},
            candidates: [
              {{ ...midCands[0], code: "600509", name: "同板BK1", board_code: "BK1" }},
              midCands[1],
              {{ ...midCands[1], code: "600503", name: "第三只BK3", board_code: "BK3", board_name: "化工" }},
            ],
            decision_gates: {{ market_ok: true, sentiment_ok: true, buy_cutoff_hit: false, sell_cutoff_hit: false, blocked_reasons: [] }},
          }},
          trackedQuotes: {{ is_closed: false, quotes_by_code: {{}}, boards_by_code: {{}} }},
          localAccount: acct,
          userSettings: {{ ...st.DEFAULT_USER_SETTINGS }},
          accountDefaults: input.account_cfg,
        }});

        // 5. Anti-lookahead EOD settlement: queue 14:30 order too, then drop BOTH below ma5 at close ->
        //    midday 600501 MUST STILL FILL (triggerSource="midday"), close_decision 600502 MUST VOID!
        acct = eng.queuePendingOrder(acct, {{
          tradeDate: "2026-12-25", sourceSlot: "close_decision", side: "BUY",
          code: "600502", name: "午盘龙B", boardCode: "BK2", boardName: "电力",
          score: 82, ma5: 10.10, shares: evClsAfterMid.buySignals[0].shares,
          refPrice: 10.40, maxBuyPrice: 10.56, stopLoss: 9.99, takeProfit: 11.23, reason: "尾盘买入",
        }});
        const settled = eng.settleLocalAccountDay(acct, {{
          trade_date: "2026-12-25",
          quotes_by_code: {{
            "600501": {{ open: 10.10, high: 10.55, low: 9.90, close: 9.95, prev_close: 10.00, limit_down: 9.00, limit_up: 11.00, suspended: false, corporate_actions: [] }},
            "600502": {{ open: 10.10, high: 10.45, low: 9.85, close: 9.90, prev_close: 10.00, limit_down: 9.00, limit_up: 11.00, suspended: false, corporate_actions: [] }},
          }},
          zt_codes: [], boards_by_code: {{}},
          benchmark_closes: {{ "000001": 3400, "000300": 4000, "399001": 11000, "399006": 2200, "000688": 1000 }},
          benchmark_prev_closes: {{ "000001": 3400, "000300": 4000, "399001": 11000, "399006": 2200, "000688": 1000 }},
        }}, {{ tradeDate: "2026-12-25", feesCfg: input.account_cfg.fees, maxPositions: 2, maxDrawdownPausePct: 0.15 }});

        console.log(JSON.stringify({{
          defaultMidday,
          offEnabled: offSettings.enableMiddayTrading,
          midOnCodes: evMidOn.buySignals.map(s => s.code),
          midOnFirstShares: evMidOn.buySignals[0]?.shares || 0,
          midOffCodes: evMidOff.buySignals.map(s => s.code),
          midOffBlocked: evMidOff.blockedReasons,
          midSellCodes: evMidSell.sellAlerts.map(s => s.code),
          clsAfterMidCodes: evClsAfterMid.buySignals.map(s => s.code),
          settledPosCodes: settled.account.positions.map(p => p.code),
          settledTriggers: settled.account.trades.map(t => [t.code, t.triggerSource]),
        }}));
        """,
        {"account_cfg": account_cfg},
    )

    assert js_out["defaultMidday"] is True
    assert js_out["offEnabled"] is False
    assert js_out["midOnCodes"] == ["600501", "600502"]
    assert js_out["midOnFirstShares"] == py_size["shares"]
    assert js_out["midOffCodes"] == []
    assert any("午盘" in r for r in js_out["midOffBlocked"])
    assert js_out["midSellCodes"] == ["600102"]
    assert js_out["clsAfterMidCodes"] == ["600502"]
    assert js_out["settledPosCodes"] == ["600501"]
    assert ["600501", "midday"] in js_out["settledTriggers"]
