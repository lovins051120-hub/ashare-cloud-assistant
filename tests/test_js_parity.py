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
          blockedReason: replayed.blockedReason,
          blockedDate: replayed.blockedDate,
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
    # Strict calendar gap halt: missing T+2 (12-24 eod_settlement=null) stops cleanly at D1 (12-23) without skipping!
    assert js_out["settledDates"] == ["2026-12-23"]
    assert js_out["blockedReason"] == "MISSING_HISTORY_DAY"
    assert js_out["blockedDate"] == "2026-12-24"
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
    # Strictly causal: neither midday 600501 nor close_decision 600502 is retroactively voided by 15:00 close < ma5!
    assert js_out["settledPosCodes"] == ["600501", "600502"]
    assert ["600501", "midday"] in js_out["settledTriggers"]
    assert ["600502", "close_decision"] in js_out["settledTriggers"]


def test_backtest_js_shard_merge_and_full_python_parity() -> None:
    from datetime import date, timedelta

    from ashare.backtest.engine import (
        BENCHMARK_TO_BS_CODE,
        BacktestDataset,
        build_effective_account_cfg,
        extract_backtest_pack,
        run_pack_backtest_simulation,
    )
    from ashare.backtest.pack import merge_monthly_shards, split_pack_into_monthly_shards
    from ashare.config import load_settings

    backtest_js_url = (REPO_ROOT / "site" / "js" / "backtest.js").resolve().as_uri()
    account_cfg = load_account_config()
    settings = load_settings()

    # Build 3-month synthetic dataset (2026-05-15 -> 70 weekdays across June, July, August)
    days: list[str] = []
    cur = date.fromisoformat("2026-05-15")
    while len(days) < 70:
        if cur.weekday() < 5:
            days.append(cur.isoformat())
        cur += timedelta(days=1)

    raw_bars: dict[str, dict[str, dict]] = {}
    hfq_bars: dict[str, dict[str, dict]] = {}
    ipo_dates: dict[str, str] = {}
    dividends: dict[str, list[dict]] = {}
    stock_names: dict[str, str] = {}
    benchmarks: dict[str, dict[str, dict]] = {bc: {} for bc in BENCHMARK_TO_BS_CODE}

    for bc in BENCHMARK_TO_BS_CODE:
        prev_c = 3000.0
        step = 1.004 if bc == "399006" else (0.999 if bc == "000688" else 1.001)
        for d in days:
            cl = round(prev_c * step, 2)
            benchmarks[bc][d] = {"open": prev_c, "high": max(prev_c, cl), "low": min(prev_c, cl), "close": cl, "preclose": prev_c, "amount": 5e11}
            prev_c = cl

    # Breadth stocks for ~65 sentiment
    for i in range(10):
        c = f"3000{i:02d}"
        ipo_dates[c] = "2020-01-01"
        raw_bars[c] = {}
        for d in days:
            cl = 12.00 if i < 2 else (10.20 if i < 6 else 9.90)
            raw_bars[c][d] = {"open": 10.0, "high": max(10.0, cl), "low": min(10.0, cl), "close": cl, "preclose": 10.0, "volume": 100000, "amount": 1e8, "turn": 5.0, "tradestatus": 1, "isST": 0}

    # Stock A: 600301 expensive (75元) — unaffordable for 2000/5000
    # Stock B: 600302 affordable (~10元), cash+bonus dividend in July + closed_ld rollover
    # Stock C: 600303 affordable (~12元), steady breakout
    for code, name, base_px, amt_mult in (
        ("600301", "高价蓝筹", 75.0, 2.9),
        ("600302", "低价龙头", 10.0, 2.7),
        ("600303", "电力中军", 12.0, 2.5),
    ):
        raw_bars[code] = {}
        hfq_bars[code] = {}
        ipo_dates[code] = "2018-01-01"
        dividends[code] = []
        stock_names[code] = name
        prev_r = base_px
        for idx, d in enumerate(days):
            if idx < 22:
                cl = round(prev_r * 1.001, 2)
                amt = 2.0e8
                tr = 1.0
            elif idx in (22, 34, 48):
                cl = round(prev_r * 1.052, 2)
                amt = 2.0e8 * amt_mult
                tr = 7.5
            else:
                cl = round(prev_r * 1.004, 2)
                amt = 2.2e8
                tr = 6.0
            raw_bars[code][d] = {"open": prev_r, "high": round(max(prev_r, cl) * 1.005, 2), "low": round(min(prev_r, cl) * 0.995, 2), "close": cl, "preclose": prev_r, "volume": 300000, "amount": amt, "turn": tr, "tradestatus": 1, "isST": 0}
            hfq_bars[code][d] = {"open": round(prev_r * 2.0, 2), "high": round(max(prev_r, cl) * 1.005 * 2.0, 2), "low": round(min(prev_r, cl) * 0.995 * 2.0, 2), "close": round(cl * 2.0, 2), "preclose": round(prev_r * 2.0, 2), "volume": 300000, "amount": amt}
            prev_r = cl

    # Inject cash + stock bonus dividend on 600302 in July
    july_days = [d for d in days if d.startswith("2026-07")]
    div_d = july_days[5]
    pre_div_c = raw_bars["600302"][days[days.index(div_d) - 1]]["close"]
    ex_pc = round((pre_div_c - 0.50) / 1.2, 2)
    dividends["600302"].append({"code": "600302", "ex_dividend_date": div_d, "cash_div_per_share": 0.50, "stock_div_per_share": 0.20})
    prev_ex = ex_pc
    for d_after in days[days.index(div_d) :]:
        nxt = round(prev_ex * 1.005, 2)
        raw_bars["600302"][d_after].update({"preclose": prev_ex, "open": prev_ex, "high": round(nxt * 1.005, 2), "low": round(prev_ex * 0.995, 2), "close": nxt})
        prev_ex = nxt

    june_days = [d for d in days if d.startswith("2026-06")]
    aug_days = [d for d in days if d.startswith("2026-08")]
    start_d, end_d = june_days[0], aug_days[-1]

    ds = BacktestDataset(
        trading_days=days,
        raw_bars=raw_bars,
        hfq_bars=hfq_bars,
        ipo_dates=ipo_dates,
        dividends=dividends,
        benchmarks=benchmarks,
        stock_names=stock_names,
    )
    full_pack = extract_backtest_pack(ds, start_date=start_d, end_date=end_d)
    index_obj, shards = split_pack_into_monthly_shards(full_pack, version="20261226-1")
    merged_py = merge_monthly_shards(index_obj, shards)

    scenarios = [
        {"name": "tiny_2000_close", "capital": 2000.0, "rate": 0.0005, "cmin": 5.0, "max_pos": 2, "mode": "close_t", "bench": "000001", "start": start_d, "end": end_d},
        {"name": "small_5000_open_free5", "capital": 5000.0, "rate": 0.0005, "cmin": 0.0, "max_pos": 2, "mode": "open_t1", "bench": "399006", "start": start_d, "end": end_d},
        {"name": "odd_12345_high_comm_1pos", "capital": 12345.67, "rate": 0.0025, "cmin": 5.0, "max_pos": 1, "mode": "close_t", "bench": "000688", "start": july_days[0], "end": aug_days[-1]},
        {"name": "large_100000_open_t1", "capital": 100000.0, "rate": 0.0005, "cmin": 5.0, "max_pos": 2, "mode": "open_t1", "bench": "000300", "start": start_d, "end": end_d},
    ]

    py_results = {}
    for sc in scenarios:
        eff_cfg = build_effective_account_cfg(
            account_cfg,
            commission_rate=sc["rate"],
            commission_min=sc["cmin"],
            max_positions=sc["max_pos"],
        )
        py_results[sc["name"]] = run_pack_backtest_simulation(
            merged_py,
            start_date=sc["start"],
            end_date=sc["end"],
            initial_capital=sc["capital"],
            benchmark_code=sc["bench"],
            entry_mode=sc["mode"],
            account_cfg=eff_cfg,
            settings_cfg=settings,
        )

    js_out = _run_node(
        f"""
        import * as eng from {json.dumps(ENGINE_JS_URL)};
        import * as bt from {json.dumps(backtest_js_url)};
        const input = JSON.parse(await new Response(process.stdin).text());

        // 1. Verify engine.js calcSingleOrderSize edge guards (remainingSlots<=0, remainingCash<=0, float 2500*1.15===2875)
        const zeroSlot = eng.calcSingleOrderSize(10.0, {{ remainingCash: 10000, remainingSlots: 0, totalEquity: 10000 }});
        const zeroCash = eng.calcSingleOrderSize(10.0, {{ remainingCash: 0, remainingSlots: 2, totalEquity: 10000 }});
        const floatExact = eng.calcSingleOrderSize(1.15, {{ remainingCash: 5800, remainingSlots: 2, totalEquity: 5800 }});

        // 2. Verify resolveBacktestDateRange presets, clamping, weekend convergence, and invalid ranges
        const r1y = bt.resolveBacktestDateRange(input.index, {{ preset: "1y" }});
        const rWeekend = bt.resolveBacktestDateRange(input.index, {{ preset: "custom", startDate: "2026-06-06", endDate: "2026-06-21" }});
        const rInverted = bt.resolveBacktestDateRange(input.index, {{ preset: "custom", startDate: "2026-08-01", endDate: "2026-06-01" }});
        const rOutRange = bt.resolveBacktestDateRange(input.index, {{ preset: "custom", startDate: "2025-01-01", endDate: "2026-06-15" }});
        const rOneDay = bt.resolveBacktestDateRange(input.index, {{ preset: "custom", startDate: input.index.trading_days[0], endDate: input.index.trading_days[0] }});

        // 3. Merge shards & run all scenarios
        const merged = bt.mergeBacktestShards(input.index, Object.values(input.shards));
        const results = {{}};
        for (const sc of input.scenarios) {{
          results[sc.name] = bt.runBacktestFromPack(merged, {{
            startDate: sc.start,
            endDate: sc.end,
            initialCapital: sc.capital,
            benchmarkCode: sc.bench,
            entryMode: sc.mode,
            userSettings: {{
              commissionRate: sc.rate,
              commissionMin: sc.cmin,
              maxPositions: sc.max_pos,
              benchmark: sc.bench,
            }},
            accountDefaults: input.account_cfg,
          }});
        }}
        const badCap = bt.runBacktestFromPack(merged, {{ startDate: input.index.start_date, endDate: input.index.end_date, initialCapital: -100 }});
        console.log(JSON.stringify({{ zeroSlot, zeroCash, floatExact, r1y, rWeekend, rInverted, rOutRange, rOneDay, results, badCap }}));
        """,
        {
            "index": index_obj,
            "shards": shards,
            "scenarios": scenarios,
            "account_cfg": account_cfg,
        },
    )

    assert js_out["zeroSlot"]["eligible"] is False
    assert js_out["zeroCash"]["eligible"] is False
    assert js_out["floatExact"]["consolidated"] is False  # 2500 * 1.15 == 2875.00 >= a_min(2875), must NOT spuriously consolidate!
    assert js_out["r1y"]["ok"] is True and js_out["r1y"]["startDate"] == index_obj["start_date"]
    assert js_out["rWeekend"]["ok"] is True and js_out["rWeekend"]["startDate"] == "2026-06-08" and js_out["rWeekend"]["endDate"] == "2026-06-19"
    assert js_out["rInverted"]["ok"] is False
    assert js_out["rOutRange"]["ok"] is False
    assert js_out["rOneDay"]["ok"] is False
    assert js_out["badCap"]["ok"] is False

    for sc in scenarios:
        js_r = js_out["results"][sc["name"]]
        py_r = py_results[sc["name"]]
        assert js_r["ok"] is True, f"{sc['name']} failed in JS: {js_r.get('error')}"
        assert js_r["summary"] == py_r["summary"], f"Summary mismatch in {sc['name']}"
        assert js_r["navHistory"] == py_r["nav_curve"], f"NAV mismatch in {sc['name']}"
        assert js_r["trades"] == py_r["trades"], f"Trades mismatch in {sc['name']}"


def test_task2_primitives_js_parity() -> None:
    from ashare.backtest.engine import compute_corporate_action_adjustment
    from ashare.engine.screener import (
        classify_stop_exit,
        compute_market_regime,
        resolve_effective_max_positions,
        update_trailing_stop,
    )
    from ashare.config import load_settings

    account_cfg = load_account_config()
    strat = load_settings()["strategy"]
    free5_cfg = json.loads(json.dumps(account_cfg))
    free5_cfg["fees"]["commission_min"] = 0.0

    prior_19 = [100.0] * 19
    regime_inputs = {
        "000001": {"prior_closes": prior_19, "current_close": 101.0},
        "000300": {"prior_closes": prior_19, "current_close": 100.0},
        "399006": {"prior_closes": prior_19, "current_close": 103.0},
        "000688": {"prior_closes": prior_19, "current_close": 98.0},
    }
    py_regime = compute_market_regime(regime_inputs)
    py_eff_def = resolve_effective_max_positions(base_max_positions=2, regime="attack", live_cycle_dd=0.085, buy_paused=False, drawdown_mode="cooldown", risk_cfg=account_cfg["risk"])
    py_elastic = calc_single_order_size(105.0, remaining_cash=18888.0, remaining_slots=2, total_equity=18888.0, account_cfg=free5_cfg)
    py_allin = calc_single_order_size(135.0, remaining_cash=18888.0, remaining_slots=2, total_equity=18888.0, account_cfg=free5_cfg)
    py_trail_be = update_trailing_stop(avg_cost=10.0, peak_price=10.60, current_stop_loss=9.50, current_stage="initial", strategy_cfg=strat)
    py_trail_t1 = update_trailing_stop(avg_cost=10.0, peak_price=11.00, current_stop_loss=10.02, current_stage="breakeven", strategy_cfg=strat)
    py_trail_t2 = update_trailing_stop(avg_cost=10.0, peak_price=12.50, current_stop_loss=10.23, current_stage="trailing_1", strategy_cfg=strat)
    py_adj = compute_corporate_action_adjustment(
        shares=200, avg_cost=20.0, last_close=26.0, prev_close=13.0, stop_loss=24.44, take_profit=0.0, peak_price=26.0,
        div_event={"cash_div_per_share": 0.0, "stock_div_per_share": 1.0},
    )
    py_cls = [classify_stop_exit(st, is_gap_open=gap)[0] for st in ("initial", "breakeven", "trailing_1", "trailing_2") for gap in (False, True)]

    js_out = _run_node(
        f"""
        import * as eng from {json.dumps(ENGINE_JS_URL)};
        const inp = JSON.parse(await new Response(process.stdin).text());
        console.log(JSON.stringify({{
          regime: eng.computeMarketRegime(inp.regime_inputs),
          eff_def: eng.resolveEffectiveMaxPositions({{ baseMaxPositions: 2, regime: "attack", liveCycleDd: 0.085, buyPaused: false, drawdownMode: "cooldown", riskCfg: inp.account_cfg.risk }}),
          elastic: eng.calcSingleOrderSize(105.0, {{ remainingCash: 18888.0, remainingSlots: 2, totalEquity: 18888.0, accountCfg: inp.free5_cfg }}),
          allin: eng.calcSingleOrderSize(135.0, {{ remainingCash: 18888.0, remainingSlots: 2, totalEquity: 18888.0, accountCfg: inp.free5_cfg }}),
          trail_be: eng.updateTrailingStop({{ avgCost: 10.0, peakPrice: 10.60, currentStopLoss: 9.50, currentStage: "initial", strategyCfg: inp.strat }}),
          trail_t1: eng.updateTrailingStop({{ avgCost: 10.0, peakPrice: 11.00, currentStopLoss: 10.02, currentStage: "breakeven", strategyCfg: inp.strat }}),
          trail_t2: eng.updateTrailingStop({{ avgCost: 10.0, peakPrice: 12.50, currentStopLoss: 10.23, currentStage: "trailing_1", strategyCfg: inp.strat }}),
          adj: eng.computeCorporateActionAdjustment({{ shares: 200, avgCost: 20.0, lastClose: 26.0, prevClose: 13.0, stopLoss: 24.44, takeProfit: 0.0, peakPrice: 26.0, divEvent: {{ cash_div_per_share: 0.0, stock_div_per_share: 1.0 }} }}),
          cls: ["initial", "breakeven", "trailing_1", "trailing_2"].flatMap(st => [false, true].map(g => eng.classifyStopExit(st, {{ isGapOpen: g }}).triggerSource)),
        }}));
        """,
        {"regime_inputs": regime_inputs, "account_cfg": account_cfg, "free5_cfg": free5_cfg, "strat": strat},
    )

    assert js_out["regime"]["regime"] == py_regime["regime"]
    assert js_out["regime"]["regime_code"] == py_regime["regime_code"]
    assert js_out["regime"]["above_count"] == py_regime["above_count"]
    assert js_out["eff_def"]["effective_max_positions"] == py_eff_def["effective_max_positions"]
    assert js_out["eff_def"]["defensive_single_slot"] == py_eff_def["defensive_single_slot"]
    assert js_out["elastic"]["shares"] == py_elastic["shares"] and js_out["elastic"]["consolidated"] == py_elastic["consolidated"]
    assert js_out["allin"]["shares"] == py_allin["shares"] and js_out["allin"]["consolidated"] == py_allin["consolidated"]
    assert js_out["trail_be"] == py_trail_be
    assert js_out["trail_t1"] == py_trail_t1
    assert js_out["trail_t2"] == py_trail_t2
    assert js_out["adj"]["newPeakPrice"] == py_adj["new_peak_price"]
    assert js_out["cls"] == py_cls


def test_task3_local_account_trailing_ma10_defensive_and_cooldown_js_parity() -> None:
    account_cfg = load_account_config()
    js_out = _run_node(
        f"""
        import * as eng from {json.dumps(ENGINE_JS_URL)};
        const input = JSON.parse(await new Response(process.stdin).text());

        // 1. Legacy position migration + causal EOD trailing stop ratchet + next-day trailing_profit
        let acct = eng.initLocalAccount(20000, "2026-12-10", "2026-12-10");
        acct.cash = 10000;
        acct.positions = [{{
          code: "600101", name: "趋势龙", boardCode: "BK1", boardName: "半导体",
          shares: 1000, sellableShares: 1000, avgCost: 10.00, buyDate: "2026-12-09",
          lastClose: 10.00, stopLoss: 9.50, takeProfit: 0.0,
          pendingSellRollover: false, rolloverReason: "", trackingStatus: "tracked"
        }}];
        const s1 = eng.settleLocalAccountDay(acct, {{
          trade_date: "2026-12-11",
          market_regime: {{ regime: "attack", regime_code: 2 }},
          sentiment_score: 65,
          quotes_by_code: {{
            "600101": {{ open: 10.10, high: 11.20, low: 10.30, close: 11.10, prev_close: 10.00, ma10: 10.00, limit_down: 9.00, limit_up: 11.00, suspended: false, corporate_actions: [] }}
          }},
          zt_codes: [], boards_by_code: {{}},
          benchmark_closes: {{ "000001": 3400 }}, benchmark_prev_closes: {{ "000001": 3400 }},
        }}, {{ tradeDate: "2026-12-11", feesCfg: input.account_cfg.fees, maxPositions: 2, riskCfg: input.account_cfg.risk }});

        const s2 = eng.settleLocalAccountDay(s1.account, {{
          trade_date: "2026-12-14",
          market_regime: {{ regime: "attack", regime_code: 2 }},
          sentiment_score: 65,
          quotes_by_code: {{
            "600101": {{ open: 10.90, high: 10.95, low: 10.35, close: 10.50, prev_close: 11.10, ma10: 10.20, limit_down: 9.99, limit_up: 12.21, suspended: false, corporate_actions: [] }}
          }},
          zt_codes: [], boards_by_code: {{}},
          benchmark_closes: {{ "000001": 3400 }}, benchmark_prev_closes: {{ "000001": 3400 }},
        }}, {{ tradeDate: "2026-12-14", feesCfg: input.account_cfg.fees, maxPositions: 2, riskCfg: input.account_cfg.risk }});

        // 2. evaluateUserSignals: 8% drawdown caps slots to 1 (full cash allowed, Option B), caution blocks buys, MA10 sell alert fires
        let acctDef = eng.initLocalAccount(10000, "2026-12-10", "2026-12-10");
        acctDef.cash = 9000;
        acctDef.unitNav = 0.90;
        acctDef.peakUnitNav = 1.00;
        acctDef.allTimePeakUnitNav = 1.00;
        acctDef.currentDrawdownPct = 0.10;
        const cands2 = [
          {{ code: "600201", name: "龙A", board_code: "BK1", board_name: "半导体", board_stage: "走强", score: 90, ma5: 10.0, price: 10.20, ref_price: 10.20, prev_close: 10.0, max_buy_price: 10.35, stop_loss: 9.80, take_profit: 0.0, breakeven_trigger_price: 10.81, abandon_rule: "破5日线放弃", reason: "强", qualifies_public_rules: true, rule_block_reasons: [] }},
          {{ code: "600202", name: "龙B", board_code: "BK2", board_name: "电力", board_stage: "走强", score: 88, ma5: 10.0, price: 10.20, ref_price: 10.20, prev_close: 10.0, max_buy_price: 10.35, stop_loss: 9.80, take_profit: 0.0, breakeven_trigger_price: 10.81, abandon_rule: "破5日线放弃", reason: "强", qualifies_public_rules: true, rule_block_reasons: [] }},
        ];
        const evDef = eng.evaluateUserSignals({{
          slot: "close_decision",
          latestData: {{ slot: "close_decision", target_trade_date: "2026-12-11", sentiment: {{ score: 65 }}, market_regime: {{ regime: "attack", regime_code: 2 }}, candidates: cands2, decision_gates: {{ market_ok: true, sentiment_ok: true, buy_cutoff_hit: false, sell_cutoff_hit: false, blocked_reasons: [] }} }},
          trackedQuotes: {{ is_closed: false, quotes_by_code: {{}}, boards_by_code: {{}} }},
          localAccount: acctDef,
          userSettings: {{ benchmark: "000001", commissionRate: 0.0005, commissionMin: 5.0, maxPositions: 2 }},
          accountDefaults: input.account_cfg,
        }});
        const evCaut = eng.evaluateUserSignals({{
          slot: "close_decision",
          latestData: {{ slot: "close_decision", target_trade_date: "2026-12-11", sentiment: {{ score: 65 }}, market_regime: {{ regime: "caution", regime_code: 1 }}, candidates: cands2, decision_gates: {{ market_ok: false, sentiment_ok: true, buy_cutoff_hit: false, sell_cutoff_hit: false, blocked_reasons: ["仅1/4核心指数站上20日线"] }} }},
          trackedQuotes: {{ is_closed: false, quotes_by_code: {{}}, boards_by_code: {{}} }},
          localAccount: acctDef,
          userSettings: {{ benchmark: "000001", commissionRate: 0.0005, commissionMin: 5.0, maxPositions: 2 }},
          accountDefaults: input.account_cfg,
        }});

        // 3. 15% RISK_PAUSE -> 10 trading days cooldown -> RISK_RESUME preserving allTimePeakUnitNav
        let acctCd = eng.initLocalAccount(10000, "2026-11-30", "2026-11-30");
        acctCd.cash = 8000;
        let cd = eng.settleLocalAccountDay(acctCd, {{
          trade_date: "2026-12-01", market_regime: {{ regime: "attack", regime_code: 2 }}, sentiment_score: 60,
          quotes_by_code: {{}}, zt_codes: [], boards_by_code: {{}},
          benchmark_closes: {{ "000001": 3400 }}, benchmark_prev_closes: {{ "000001": 3400 }},
        }}, {{ tradeDate: "2026-12-01", feesCfg: input.account_cfg.fees, maxPositions: 2, riskCfg: input.account_cfg.risk }}).account;
        const pausedDay0 = cd.pauseTradingDays;
        for (let i = 2; i <= 10; i += 1) {{
          const d = `2026-12-${{String(i).padStart(2, "0")}}`;
          cd = eng.settleLocalAccountDay(cd, {{
            trade_date: d, market_regime: {{ regime: "attack", regime_code: 2 }}, sentiment_score: 60,
            quotes_by_code: {{}}, zt_codes: [], boards_by_code: {{}},
            benchmark_closes: {{ "000001": 3400 }}, benchmark_prev_closes: {{ "000001": 3400 }},
          }}, {{ tradeDate: d, feesCfg: input.account_cfg.fees, maxPositions: 2, riskCfg: input.account_cfg.risk }}).account;
        }}
        const pausedAfter9 = cd.buyPaused;
        cd = eng.settleLocalAccountDay(cd, {{
          trade_date: "2026-12-11", market_regime: {{ regime: "attack", regime_code: 2 }}, sentiment_score: 55,
          quotes_by_code: {{}}, zt_codes: [], boards_by_code: {{}},
          benchmark_closes: {{ "000001": 3400 }}, benchmark_prev_closes: {{ "000001": 3400 }},
        }}, {{ tradeDate: "2026-12-11", feesCfg: input.account_cfg.fees, maxPositions: 2, riskCfg: input.account_cfg.risk }}).account;

        console.log(JSON.stringify({{
          d1Pos: s1.account.positions[0],
          d2PosLen: s2.account.positions.length,
          d2Trigger: s2.account.trades[0]?.triggerSource,
          defBuyCodes: evDef.buySignals.map(b => b.code),
          defBuyShares: evDef.buySignals[0]?.shares || 0,
          cautBuyCodes: evCaut.buySignals.map(b => b.code),
          pausedDay0,
          pausedAfter9,
          resumedPaused: cd.buyPaused,
          resumedPeak: cd.peakUnitNav,
          resumedAllTimePeak: cd.allTimePeakUnitNav,
          resumedTopSide: cd.trades[0]?.side,
        }}));
        """,
        {"account_cfg": account_cfg},
    )

    assert js_out["d1Pos"]["peakPrice"] == 11.20
    assert js_out["d1Pos"]["trailingStage"] == "trailing_1"
    assert js_out["d1Pos"]["stopLoss"] == 10.42
    assert js_out["d2PosLen"] == 0
    assert js_out["d2Trigger"] == "trailing_profit"
    assert js_out["defBuyCodes"] == ["600201"]
    assert js_out["defBuyShares"] == 400  # Revised Option A: 10% drawdown caps total & single exposure at 50% (~4500 -> 400 shares @ 10.21)
    assert js_out["cautBuyCodes"] == []
    assert js_out["pausedDay0"] == 0
    assert js_out["pausedAfter9"] is True
    assert js_out["resumedPaused"] is False
    assert js_out["resumedPeak"] == pytest.approx(0.80, abs=1e-4)
    assert js_out["resumedAllTimePeak"] == pytest.approx(1.00, abs=1e-4)
    assert js_out["resumedTopSide"] == "RISK_RESUME"


def test_task5_backtest_drawdown_modes_and_trailing_js_parity() -> None:
    from ashare.backtest.engine import BENCHMARK_TO_BS_CODE, build_effective_account_cfg, run_pack_backtest_simulation
    from ashare.config import load_settings

    backtest_js_url = (REPO_ROOT / "site" / "js" / "backtest.js").resolve().as_uri()
    account_cfg = load_account_config()
    settings = load_settings()

    from datetime import date, timedelta

    dd_days: list[str] = []
    cur = date.fromisoformat("2026-06-01")
    while len(dd_days) < 22:
        if cur.weekday() < 5:
            dd_days.append(cur.isoformat())
        cur += timedelta(days=1)

    pack = {
        "schema_version": 1,
        "max_hold_trading_days": 0,
        "strategy": settings["strategy"],
        "days": dd_days,
        "sentiment": [65.0] * len(dd_days),
        "market_regime": [2] * len(dd_days),
        "benchmarks": {bc: [3000.0 + i * 2.0 for i in range(len(dd_days))] for bc in BENCHMARK_TO_BS_CODE},
        "stocks": {"600101": "暴跌股", "600102": "趋势牛"},
        "daily_candidates": [
            [["600101", 85.0, 9.9, 10.15, 9.40, 0.0]] if i == 0 else ([["600102", 85.0, 9.9, 10.15, 9.40, 0.0]] if i in (5, 16) else [])
            for i in range(len(dd_days))
        ],
        "bars": {
            "600101": [
                [0, 10.00, 10.05, 9.95, 10.00, 9.90, 9.80, 1],
                [1, 9.00, 9.00, 9.00, 9.00, 10.00, 9.80, 1],
                [2, 8.10, 8.10, 8.10, 8.10, 9.00, 9.80, 1],
                [3, 8.10, 8.40, 8.05, 8.20, 8.10, 9.50, 1],
            ],
            "600102": [
                [i, round(10.0 + (i - 5) * 0.25, 2), round(10.2 + (i - 5) * 0.25, 2), round(9.95 + (i - 5) * 0.25, 2), round(10.1 + (i - 5) * 0.25, 2), round(10.0 + max(0, i - 6) * 0.25, 2), round(9.8 + (i - 5) * 0.2, 2), 1]
                for i in range(5, len(dd_days))
            ],
        },
        "dividends": {},
    }

    eff_cfg = build_effective_account_cfg(account_cfg, max_positions=1)
    py_by_mode = {}
    for dm in ("cooldown", "lock", "off"):
        for em in ("close_t", "open_t1"):
            py_by_mode[f"{dm}:{em}"] = run_pack_backtest_simulation(
                pack, initial_capital=20000.0, entry_mode=em, drawdown_mode=dm, account_cfg=eff_cfg, settings_cfg=settings
            )

    js_out = _run_node(
        f"""
        import * as bt from {json.dumps(backtest_js_url)};
        const inp = JSON.parse(await new Response(process.stdin).text());
        const out = {{}};
        for (const dm of ["cooldown", "lock", "off"]) {{
          for (const em of ["close_t", "open_t1"]) {{
            out[`${{dm}}:${{em}}`] = bt.runBacktestFromPack(inp.pack, {{
              initialCapital: 20000.0,
              entryMode: em,
              drawdownMode: dm,
              userSettings: {{ maxPositions: 1, commissionRate: 0.0005, commissionMin: 5.0 }},
              accountDefaults: inp.account_cfg,
            }});
          }}
        }}
        console.log(JSON.stringify(out));
        """,
        {"pack": pack, "account_cfg": account_cfg},
    )

    for key, py_r in py_by_mode.items():
        js_r = js_out[key]
        assert js_r["ok"] is True, f"{key}: {js_r.get('error')}"
        assert js_r["summary"] == py_r["summary"], f"Summary mismatch in {key}"
        assert js_r["navHistory"] == py_r["nav_curve"], f"NAV mismatch in {key}"
        assert js_r["trades"] == py_r["trades"], f"Trades mismatch in {key}"


def test_review_fixes_storage_roundtrip_one_word_ld_ma10_and_sparse_pack_strategy() -> None:
    from ashare.account.paper import settle_afterhours
    from ashare.backtest.engine import BENCHMARK_TO_BS_CODE, run_pack_backtest_simulation
    from ashare.config import load_settings

    account_cfg = load_account_config()
    settings = load_settings()
    storage_js_url = (Path(__file__).resolve().parents[1] / "site" / "js" / "storage.js").resolve().as_uri()
    backtest_js_url = (Path(__file__).resolve().parents[1] / "site" / "js" / "backtest.js").resolve().as_uri()

    # 1. Critical #1: storage.js saveLocalAccount -> loadLocalAccount & backup round-trip MUST preserve all 8 risk/trailing fields
    # 2. Important #3: one-word limit-down closing below MA10 (with limit_down > stop_loss) MUST set pending_sell_rollover=True
    # 3. Important #7: sparse pack.strategy={} in open_t1 MUST default to trailing (take_profit=0.0), matching Python
    sparse_pack = {
        "schema_version": 1,
        "max_hold_trading_days": 0,
        "strategy": {},
        "days": ["2026-06-01", "2026-06-02", "2026-06-03", "2026-06-04"],
        "sentiment": [65.0, 65.0, 65.0, 65.0],
        "market_regime": [2, 2, 2, 2],
        "benchmarks": {bc: [3000.0, 3010.0, 3020.0, 3030.0] for bc in BENCHMARK_TO_BS_CODE},
        "stocks": {"600101": "稀疏包测试", "600102": "跌停破MA10"},
        "daily_candidates": [
            [["600101", 85.0, 9.9, 10.15, 9.40, 0.0]],
            [],
            [],
            [],
        ],
        "bars": {
            "600101": [
                [0, 10.00, 10.10, 9.95, 10.00, 9.90, 9.80, 1],
                # Day 1 open_t1 buys at 10.01 -> Day 2 rallies +10% to 11.00 (old +8% fixed TP would sell; trailing holds!)
                [1, 10.00, 10.15, 9.95, 10.10, 10.00, 9.85, 1],
                [2, 10.20, 11.00, 10.15, 10.95, 10.10, 9.90, 1],
                [3, 10.95, 11.20, 10.90, 11.10, 10.95, 10.00, 1],
            ]
        },
        "dividends": {},
    }
    py_sparse = run_pack_backtest_simulation(
        sparse_pack, initial_capital=20000.0, entry_mode="open_t1", drawdown_mode="cooldown", account_cfg=account_cfg, settings_cfg=settings
    )
    assert [t["side"] for t in py_sparse["trades"]] == ["BUY"]  # Held past +8%!

    # Backtest one-word limit-down below MA10 while limit_down > stop_loss (cost=10, stop=9.40, day1 close=10.50 -> day2 one-word LD=9.45 > 9.40, ma10=9.80)
    ld_ma10_pack = {
        "schema_version": 1,
        "max_hold_trading_days": 0,
        "strategy": settings["strategy"],
        "days": ["2026-06-01", "2026-06-02", "2026-06-03", "2026-06-04"],
        "sentiment": [65.0, 65.0, 65.0, 65.0],
        "market_regime": [2, 2, 2, 2],
        "benchmarks": {bc: [3000.0] * 4 for bc in BENCHMARK_TO_BS_CODE},
        "stocks": {"600102": "跌停破MA10"},
        "daily_candidates": [[["600102", 85.0, 9.9, 10.15, 9.40, 0.0]], [], [], []],
        "bars": {
            "600102": [
                [0, 10.00, 10.05, 9.95, 10.00, 9.90, 9.80, 1],
                [1, 10.10, 10.50, 10.05, 10.50, 10.00, 9.85, 1],  # +5% (below +6% BE -> stop stays 9.40)
                [2, 9.45, 9.45, 9.45, 9.45, 10.50, 9.80, 1],      # One-word LD at 9.45 (>9.40 stop!) & < ma10(9.80) -> MUST rollover!
                [3, 9.60, 9.90, 9.55, 9.85, 9.45, 9.75, 1],       # Day 3 opens at 9.60 -> MUST execute rollover_sell!
            ]
        },
        "dividends": {},
    }
    py_ld = run_pack_backtest_simulation(
        ld_ma10_pack, initial_capital=20000.0, entry_mode="close_t", drawdown_mode="cooldown", account_cfg=account_cfg, settings_cfg=settings
    )
    assert any(t["side"] == "SELL" and t["trade_date"] == "2026-06-04" and t["trigger_source"] == "rollover_sell" for t in py_ld["trades"])

    # Paper account live settle_afterhours one-word LD below MA10
    py_paper = {
        "initial_capital": 20000.0,
        "cash": 10000.0,
        "total_shares_units": 20000.0,
        "unit_nav": 1.0,
        "peak_unit_nav": 1.0,
        "all_time_peak_unit_nav": 1.0,
        "current_drawdown_pct": 0.0,
        "global_drawdown_pct": 0.0,
        "buy_paused": False,
        "pause_trading_days": 0,
        "positions": [
            {
                "code": "600102", "name": "跌停破MA10", "board_code": "BK1", "board_name": "测试",
                "shares": 1000, "sellable_shares": 1000, "avg_cost": 10.0, "buy_date": "2026-06-01",
                "last_close": 10.50, "peak_price": 10.50, "trailing_stage": "initial",
                "stop_loss": 9.40, "take_profit": 0.0, "pending_sell_rollover": False, "rollover_reason": "",
            }
        ],
        "pending_orders": [],
        "trades": [],
        "nav_history": [],
        "benchmark_base_closes": {"000001": 3000.0},
    }
    settle_afterhours(
        py_paper,
        target_trade_date="2026-06-03",
        daily_bars_by_code={
            "600102": {"open": 9.45, "high": 9.45, "low": 9.45, "close": 9.45, "prev_close": 10.50, "ma10": 9.80, "volume_lots": 50000, "amount_yuan": 4.7e7}
        },
        zt_codes=set(),
        benchmark_closes={"000001": 3000.0},
        benchmark_prev_closes={"000001": 3000.0},
        account_cfg=account_cfg,
        settings_cfg=settings,
    )
    assert py_paper["positions"][0]["pending_sell_rollover"] is True

    js_out = _run_node(
        f"""
        import * as st from {json.dumps(storage_js_url)};
        import * as eng from {json.dumps(ENGINE_JS_URL)};
        import * as bt from {json.dumps(backtest_js_url)};
        const inp = JSON.parse(await new Response(process.stdin).text());

        // Storage round-trip test
        const mem = new Map();
        const fakeStore = {{
          getItem: k => mem.has(k) ? mem.get(k) : null,
          setItem: (k, v) => mem.set(k, String(v)),
          removeItem: k => mem.delete(k),
        }};
        const richAcct = {{
          ...eng.initLocalAccount(20000, "2026-06-05", "2026-06-05"),
          unitNav: 0.90,
          peakUnitNav: 0.95,
          allTimePeakUnitNav: 1.25,
          currentDrawdownPct: 0.0526,
          globalDrawdownPct: 0.28,
          buyPaused: true,
          pauseTradingDays: 7,
          pauseEventsCount: 2,
          resumeEventsCount: 1,
          positions: [{{
            code: "600101", name: "测试", boardCode: "BK1", boardName: "半导体",
            shares: 500, sellableShares: 500, avgCost: 10.0, buyDate: "2026-06-01",
            lastClose: 12.1, peakPrice: 12.6, trailingStage: "trailing_2",
            stopLoss: 11.84, takeProfit: 0.0, lastExDivDate: "2026-06-04",
            pendingSellRollover: false, rolloverReason: "", trackingStatus: "tracked",
          }}],
        }};
        st.saveLocalAccount(fakeStore, richAcct);
        const reloaded = st.loadLocalAccount(fakeStore);
        const backupRaw = st.exportBackupJson({{ settings: st.DEFAULT_USER_SETTINGS, account: richAcct }});
        const imported = st.parseAndValidateBackupJson(backupRaw);

        // LocalAccount one-word LD below MA10
        const ldAcct = eng.initLocalAccount(20000, "2026-06-02", "2026-06-02");
        ldAcct.cash = 10000;
        ldAcct.positions = [{{
          code: "600102", name: "跌停破MA10", boardCode: "BK1", boardName: "测试",
          shares: 1000, sellableShares: 1000, avgCost: 10.0, buyDate: "2026-06-01",
          lastClose: 10.50, peakPrice: 10.50, trailingStage: "initial",
          stopLoss: 9.40, takeProfit: 0.0, pendingSellRollover: false, rolloverReason: "", trackingStatus: "tracked",
        }}];
        const ldSettled = eng.settleLocalAccountDay(ldAcct, {{
          trade_date: "2026-06-03",
          market_regime: {{ regime: "attack", regime_code: 2 }},
          sentiment_score: 65,
          quotes_by_code: {{
            "600102": {{ open: 9.45, high: 9.45, low: 9.45, close: 9.45, prev_close: 10.50, ma10: 9.80, limit_down: 9.45, limit_up: 11.55, suspended: false, corporate_actions: [] }}
          }},
          zt_codes: [], boards_by_code: {{}},
          benchmark_closes: {{ "000001": 3000 }}, benchmark_prev_closes: {{ "000001": 3000 }},
        }}, {{ tradeDate: "2026-06-03", feesCfg: inp.account_cfg.fees, maxPositions: 2, riskCfg: inp.account_cfg.risk }});

        const jsSparse = bt.runBacktestFromPack(inp.sparse_pack, {{
          initialCapital: 20000.0, entryMode: "open_t1", drawdownMode: "cooldown",
          userSettings: {{ maxPositions: 2, commissionRate: 0.0005, commissionMin: 5.0 }},
          accountDefaults: inp.account_cfg,
        }});
        const jsLd = bt.runBacktestFromPack(inp.ld_ma10_pack, {{
          initialCapital: 20000.0, entryMode: "close_t", drawdownMode: "cooldown",
          userSettings: {{ maxPositions: 2, commissionRate: 0.0005, commissionMin: 5.0 }},
          accountDefaults: inp.account_cfg,
        }});

        console.log(JSON.stringify({{ reloaded, imported: imported.account, ldRollover: ldSettled.account.positions[0].pendingSellRollover, jsSparse, jsLd }}));
        """,
        {"account_cfg": account_cfg, "sparse_pack": sparse_pack, "ld_ma10_pack": ld_ma10_pack},
    )

    for copy_acct in (js_out["reloaded"], js_out["imported"]):
        assert copy_acct["allTimePeakUnitNav"] == 1.25
        assert copy_acct["globalDrawdownPct"] == 0.28
        assert copy_acct["pauseTradingDays"] == 7
        assert copy_acct["pauseEventsCount"] == 2
        assert copy_acct["resumeEventsCount"] == 1
        assert copy_acct["positions"][0]["peakPrice"] == 12.6
        assert copy_acct["positions"][0]["trailingStage"] == "trailing_2"
        assert copy_acct["positions"][0]["lastExDivDate"] == "2026-06-04"

    assert js_out["ldRollover"] is True
    assert js_out["jsSparse"]["summary"] == py_sparse["summary"]
    assert js_out["jsSparse"]["trades"] == py_sparse["trades"]
    assert js_out["jsLd"]["summary"] == py_ld["summary"]
    assert js_out["jsLd"]["trades"] == py_ld["trades"]


def test_round_trip_sell_fields_open_positions_and_local_sell_return_pct_parity() -> None:
    from ashare.backtest.engine import BENCHMARK_TO_BS_CODE, build_effective_account_cfg, run_pack_backtest_simulation
    from ashare.config import load_settings

    backtest_js_url = (REPO_ROOT / "site" / "js" / "backtest.js").resolve().as_uri()
    engine_js_url = (REPO_ROOT / "site" / "js" / "engine.js").resolve().as_uri()
    account_cfg = load_account_config()
    settings = load_settings()

    days = ["2026-06-01", "2026-06-02", "2026-06-03", "2026-06-04"]
    pack = {
        "schema_version": 1,
        "max_hold_trading_days": 0,
        "strategy": settings["strategy"],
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
                [0, 19.90, 20.10, 19.85, 20.00, 19.80, 19.60, 1],
                [1, 13.50, 14.20, 13.40, 14.00, 12.67, 13.20, 1],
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
    eff_cfg = build_effective_account_cfg(account_cfg, max_positions=1)
    py_res = run_pack_backtest_simulation(
        pack, initial_capital=20000.0, entry_mode="close_t", account_cfg=eff_cfg, settings_cfg=settings
    )

    js_out = _run_node(
        f"""
        import * as bt from {json.dumps(backtest_js_url)};
        import * as eng from {json.dumps(engine_js_url)};
        const inp = JSON.parse(await new Response(process.stdin).text());
        const jsRes = bt.runBacktestFromPack(inp.pack, {{
          initialCapital: 20000.0,
          entryMode: "close_t",
          userSettings: {{ maxPositions: 1, commissionRate: 0.0005, commissionMin: 5.0 }},
          accountDefaults: inp.account_cfg,
        }});
        const fees = eng.buildEffectiveAccountCfg({{ commissionRate: 0.0005, commissionMin: 5.0 }}, inp.account_cfg).fees;
        let acct = eng.initLocalAccount(20000.0, "2026-06-01");
        acct = eng.applyManualBuy(acct, {{ code: "600519", name: "测试A", shares: 500, price: 20.00, buyDate: "2026-06-01" }}, fees);
        const manualSold = eng.applyManualSell(acct, {{ code: "600519", price: 22.00, sellDate: "2026-06-02" }}, fees);

        let acct2 = eng.initLocalAccount(20000.0, "2026-06-01");
        acct2 = eng.applyManualBuy(acct2, {{ code: "600519", name: "测试A", shares: 500, price: 20.00, stopLoss: 19.00, buyDate: "2026-06-01" }}, fees);
        acct2.positions[0].sellableShares = 500;
        const eodSold = eng.settleLocalAccountDay(acct2, {{
          trade_date: "2026-06-02",
          sentiment_score: 55,
          market_regime: {{ regime: "attack", above_count: 3, total_count: 4 }},
          benchmarks: {{ "000001": 3000 }},
          quotes_by_code: {{ "600519": {{ open: 19.50, high: 19.60, low: 18.80, close: 18.90, prev_close: 20.00, ma10: 19.80, suspended: false }} }},
        }}, {{ tradeDate: "2026-06-02", feesCfg: fees, maxPositions: 1 }});

        console.log(JSON.stringify({{
          jsRes,
          manualSellTrade: manualSold.trades[0],
          eodSellTrade: eodSold.account.trades[0],
        }}));
        """,
        {"pack": pack, "account_cfg": account_cfg},
    )

    assert js_out["jsRes"]["ok"] is True
    assert js_out["jsRes"]["trades"] == py_res["trades"]
    assert js_out["jsRes"]["openPositions"] == py_res["open_positions"]
    assert len(js_out["jsRes"]["openPositions"]) == 1

    ms = js_out["manualSellTrade"]
    assert ms["side"] == "SELL"
    assert ms["costPrice"] > 20.0
    assert ms["returnPct"] > 9.0

    es = js_out["eodSellTrade"]
    assert es["side"] == "SELL"
    assert es["costPrice"] > 20.0
    assert es["returnPct"] < -4.0


def test_local_account_sell_return_pct_after_dividend_and_storage_roundtrip() -> None:
    engine_js_url = (REPO_ROOT / "site" / "js" / "engine.js").resolve().as_uri()
    storage_js_url = (REPO_ROOT / "site" / "js" / "storage.js").resolve().as_uri()
    account_cfg = load_account_config()

    js_out = _run_node(
        f"""
        import * as eng from {json.dumps(engine_js_url)};
        import * as st from {json.dumps(storage_js_url)};
        const inp = JSON.parse(await new Response(process.stdin).text());
        const fees = eng.buildEffectiveAccountCfg({{ commissionRate: 0.0005, commissionMin: 5.0 }}, inp.account_cfg).fees;

        let acct = eng.initLocalAccount(20000.0, "2026-06-01");
        acct = eng.applyManualBuy(acct, {{ code: "600200", name: "除权本地股", shares: 500, price: 20.00, stopLoss: 18.80, buyDate: "2026-06-01" }}, fees);
        const origBuyNet = acct.trades[0].netAmount;
        acct.positions[0].sellableShares = 500;

        // Day 2: 1.00 cash dividend + 0.5 stock split -> 750 shares, lower avgCost, entryCostTotal MUST remain origBuyNet
        const d2 = eng.settleLocalAccountDay(acct, {{
          trade_date: "2026-06-02",
          sentiment_score: 60,
          market_regime: {{ regime: "attack", above_count: 3, total_count: 4 }},
          benchmarks: {{ "000001": 3000 }},
          quotes_by_code: {{
            "600200": {{
              open: 13.50, high: 14.20, low: 13.40, close: 14.00, prev_close: 12.67, ma10: 13.20, suspended: false,
              corporate_actions: [{{ ex_dividend_date: "2026-06-02", cash_div_per_share: 1.00, stock_div_per_share: 0.5 }}],
            }},
          }},
        }}, {{ tradeDate: "2026-06-02", feesCfg: fees, maxPositions: 1 }});

        // Storage round-trip MUST preserve entryCostTotal & hadCorporateAction
        const reloaded = st.normalizeLocalAccount(JSON.parse(JSON.stringify(d2.account)));
        const sold = eng.applyManualSell(reloaded, {{ code: "600200", price: 13.80, sellDate: "2026-06-03" }}, fees);
        console.log(JSON.stringify({{
          origBuyNet,
          posAfterDiv: reloaded.positions[0],
          sellTrade: sold.trades[0],
          expectedRetPct: eng.roundHalfUp((sold.trades[0].realizedPnl / origBuyNet) * 100, 2),
        }}));
        """,
        {"account_cfg": account_cfg},
    )

    assert js_out["posAfterDiv"]["entryCostTotal"] == pytest.approx(js_out["origBuyNet"], abs=1e-2)
    assert js_out["posAfterDiv"]["hadCorporateAction"] is True
    assert js_out["sellTrade"]["returnPct"] == js_out["expectedRetPct"]


def test_deep_bear_ma60_regime_js_parity() -> None:
    from ashare.engine.screener import compute_market_regime

    deep_bear_prior = [120.0] * 40 + [100.0] * 19
    bull_prior = [90.0] * 40 + [100.0] * 19
    cases = {
        "deep_bear_2of4": {
            "000001": {"prior_closes": deep_bear_prior, "current_close": 102.0},
            "000300": {"prior_closes": deep_bear_prior, "current_close": 101.5},
            "399006": {"prior_closes": deep_bear_prior, "current_close": 98.0},
            "000688": {"prior_closes": deep_bear_prior, "current_close": 97.0},
        },
        "deep_bear_3of4": {
            "000001": {"prior_closes": deep_bear_prior, "current_close": 102.0},
            "000300": {"prior_closes": deep_bear_prior, "current_close": 101.5},
            "399006": {"prior_closes": deep_bear_prior, "current_close": 101.2},
            "000688": {"prior_closes": deep_bear_prior, "current_close": 97.0},
        },
        "normal_2of4": {
            "000001": {"prior_closes": bull_prior, "current_close": 102.0},
            "000300": {"prior_closes": deep_bear_prior, "current_close": 101.5},
            "399006": {"prior_closes": deep_bear_prior, "current_close": 98.0},
            "000688": {"prior_closes": deep_bear_prior, "current_close": 97.0},
        },
    }
    py_res = {k: compute_market_regime(v) for k, v in cases.items()}
    js_res = _run_node(
        f"""
        import * as eng from {json.dumps(ENGINE_JS_URL)};
        const inp = JSON.parse(await new Response(process.stdin).text());
        const out = {{}};
        for (const [k, v] of Object.entries(inp)) {{
          out[k] = eng.computeMarketRegime(v);
        }}
        console.log(JSON.stringify(out));
        """,
        cases,
    )
    for k in cases:
        assert js_res[k]["regime"] == py_res[k]["regime"]
        assert js_res[k]["regime_code"] == py_res[k]["regime_code"]
        assert js_res[k]["deep_bear_active"] == py_res[k]["deep_bear_active"]
        assert js_res[k]["required_above"] == py_res[k]["required_above"]
        assert js_res[k]["above_ma60_count"] == py_res[k]["above_ma60_count"]
        assert js_res[k]["label"] == py_res[k]["label"]


def test_stock_diagnosis_scoring_risk_and_fail_closed_js_parity() -> None:
    """Strict Python <-> JS parity for 5-dim / midday 6-dim scoring, microstructure, risk keywords, and diagnoseSingleStock."""
    from ashare.config import load_settings
    from ashare.engine.screener import (
        check_midday_microstructure_vetoes,
        compute_intraday_microstructure,
        score_stock_5dim,
        score_stock_midday_6dim,
    )
    from ashare.engine.sentiment import estimate_full_day_value
    from ashare.sources.risk_news import match_announcement_risk

    strat = load_settings()["strategy"]
    account_cfg = load_account_config()

    # 1. Parity inputs for intraday extrapolation, microstructure, 5-dim, 6-dim, vetoes, announcements
    est_cases = [
        (5.0e8, "2026-12-25 10:15:00", False),
        (5.0e8, "2026-12-25 11:30:00", False),
        (5.0e8, "2026-12-25 14:30:00", False),
        (5.0e8, "2026-12-25 15:00:00", True),
    ]
    py_est = [estimate_full_day_value(v, t, is_closed=c) for v, t, c in est_cases]

    quote_ok = {
        "price": 21.00, "prev_close": 20.00, "open": 20.30, "high": 21.15, "low": 20.20,
        "volume_lots": 50000, "amount_yuan": 103500000.0, "pct_chg": 5.0,
    }
    quote_trap = {
        "price": 20.40, "prev_close": 20.00, "open": 21.00, "high": 21.20, "low": 20.10,
        "volume_lots": 50000, "amount_yuan": 104500000.0, "pct_chg": 2.0,
    }
    py_ms_ok = compute_intraday_microstructure(quote_ok)
    py_ms_trap = compute_intraday_microstructure(quote_trap)
    py_veto_ok = check_midday_microstructure_vetoes(quote_ok, py_ms_ok, strat)
    py_veto_trap = check_midday_microstructure_vetoes(quote_trap, py_ms_trap, strat)

    score_inp = {
        "close": 21.00, "ma5": 20.20, "ma10": 19.60, "ma20": 18.80,
        "high10_close": 20.80, "vol_ratio_5d": 1.55, "est_turnover_rate_pct": 8.4,
        "amount_yuan": 3.5e8, "main_net_inflow_yuan": 1.8e7, "board_main_rank": 2,
        "lhb_net_buy_yi": 0.35,
    }
    py_s5 = score_stock_5dim(**score_inp)
    py_s6 = score_stock_midday_6dim(**score_inp, microstructure=py_ms_ok)

    ann_titles = [
        "关于控股股东减持股份计划的公告",
        "关于股东减持计划期限届满未减持的公告",
        "关于收到中国证监会立案调查通知书的公告",
        "关于2026年度利润分配预案的公告",
    ]
    py_anns = [match_announcement_risk(t) for t in ann_titles]

    js_out = _run_node(
        f"""
        import * as eng from {json.dumps(ENGINE_JS_URL)};
        const inp = JSON.parse(await new Response(process.stdin).text());
        const est = inp.est_cases.map(([v, t, c]) => eng.estimateFullDayValue(v, t, c));
        const ms_ok = eng.computeIntradayMicrostructure(inp.quote_ok);
        const ms_trap = eng.computeIntradayMicrostructure(inp.quote_trap);
        const veto_ok = eng.checkMiddayMicrostructureVetoes(inp.quote_ok, ms_ok, inp.strat);
        const veto_trap = eng.checkMiddayMicrostructureVetoes(inp.quote_trap, ms_trap, inp.strat);
        const s5 = eng.scoreStock5Dim(inp.score_inp);
        const s6 = eng.scoreStockMidday6Dim({{ ...inp.score_inp, microstructure: ms_ok }});
        const anns = inp.ann_titles.map(t => eng.matchAnnouncementRisk(t));

        // 2. Full diagnoseSingleStock scenarios (all using live model rules)
        const baseBars = Array.from({{ length: 70 }}, (_, i) => ({{
          date: `2026-09-${{String((i % 28) + 1).padStart(2, "0")}}`,
          open: 18.0 + i * 0.04,
          high: 18.4 + i * 0.04,
          low: 17.7 + i * 0.04,
          close: 18.1 + i * 0.04,
          amount_yuan: 2.2e8,
        }}));
        const baseMarket = {{
          targetTradeDate: "2026-12-25",
          marketRegime: {{ regime: "attack", regime_code: 2, above_count: 3, total_count: 4, deep_bear_active: false, required_above: 2 }},
          sentiment: {{ applicable: true, score: 65, metrics: {{ zb_rate_pct: 22.0, vol_ratio_20d: 1.12 }} }},
        }};
        const userAcct = eng.initLocalAccount(10000, "2026-12-25");
        const goodStock = {{
          code: "600584", name: "长电科技",
          price: 21.00, prev_close: 20.00, open: 20.30, high: 21.15, low: 20.20,
          pct_chg: 5.0, volume_lots: 180000, amount_yuan: 3.7e8, turnover_rate_pct: 8.4,
          main_net_inflow_yuan: 2.5e7, suspended: false, list_date: "2003-06-03",
          quote_time_bj: "2026-12-25 14:35:00", is_closed: false,
          bars: baseBars,
          board: {{ board_code: "BK0917", board_name: "半导体", stage: "走强", in_live_pool: true, main_rank: 2 }},
          lhb: {{ net_buy_yi: 0.35, days_on_list: 1, latest_date: "2026-12-24", latest_reason: "涨幅偏离" }},
          risk: {{ passed: true, reasons: [], announcements_hit: [], unlock_hits: [], preloss_hit: null }},
          dataStatus: {{ quote: {{ ok: true }}, kline: {{ ok: true }}, riskAnn: {{ ok: true }}, riskUnlock: {{ ok: true }}, riskPreloss: {{ ok: true }}, lhb: {{ ok: true }}, board: {{ ok: true }} }},
        }};

        const diagBuy = eng.diagnoseSingleStock({{ stockData: goodStock, mode: "close", marketContext: baseMarket, localAccount: userAcct, userSettings: {{}} }});
        const diagNonMb = eng.diagnoseSingleStock({{ stockData: {{ ...goodStock, code: "300750", name: "宁德时代" }}, mode: "close", marketContext: baseMarket, localAccount: userAcct, userSettings: {{}} }});
        const diagFailClosed = eng.diagnoseSingleStock({{
          stockData: {{ ...goodStock, dataStatus: {{ ...goodStock.dataStatus, riskAnn: {{ ok: false, error: "公告接口超时" }} }} }},
          mode: "close", marketContext: baseMarket, localAccount: userAcct, userSettings: {{}},
        }});
        const diagNonMainBoardSector = eng.diagnoseSingleStock({{
          stockData: {{ ...goodStock, board: {{ board_code: "BK0477", board_name: "酿酒行业", stage: "非当前主线前排", in_live_pool: false, main_rank: 1 }} }},
          mode: "close", marketContext: baseMarket, localAccount: userAcct, userSettings: {{}},
        }});
        const acctHolding = eng.applyManualBuy(userAcct, {{ code: "600584", name: "长电科技", shares: 200, price: 19.00, stopLoss: 18.20, buyDate: "2026-12-20" }}, inp.account_cfg.fees);
        const diagHeld = eng.diagnoseSingleStock({{ stockData: goodStock, mode: "close", marketContext: baseMarket, localAccount: acctHolding, userSettings: {{}} }});

        console.log(JSON.stringify({{ est, ms_ok, ms_trap, veto_ok, veto_trap, s5, s6, anns, diagBuy, diagNonMb, diagFailClosed, diagNonMainBoardSector, diagHeld }}));
        """,
        {
            "est_cases": est_cases,
            "quote_ok": quote_ok,
            "quote_trap": quote_trap,
            "strat": strat,
            "score_inp": score_inp,
            "ann_titles": ann_titles,
            "account_cfg": account_cfg,
        },
    )

    for a, b in zip(js_out["est"], py_est):
        assert a == pytest.approx(b, abs=1e-2)
    assert js_out["ms_ok"]["vwap"] == pytest.approx(py_ms_ok["vwap"], abs=1e-3)
    assert js_out["ms_ok"]["close_loc"] == pytest.approx(py_ms_ok["close_loc"], abs=1e-4)
    assert js_out["veto_ok"] == py_veto_ok
    assert len(js_out["veto_trap"]) == len(py_veto_trap) and len(js_out["veto_trap"]) >= 2
    assert js_out["s5"]["score"] == py_s5["score"]
    assert js_out["s5"]["components"] == py_s5["components"]
    assert js_out["s6"]["score"] == py_s6["score"]
    assert js_out["s6"]["components"] == py_s6["components"]
    assert js_out["anns"] == py_anns

    assert js_out["diagBuy"]["verdictCode"] == "BUY_QUALIFIED"
    assert js_out["diagBuy"]["canBuy"] is True
    assert js_out["diagBuy"]["sizing"]["shares"] >= 100
    assert js_out["diagNonMb"]["verdictCode"] == "BLOCKED_REDLINE"
    assert js_out["diagNonMb"]["canBuy"] is False
    assert js_out["diagNonMb"]["score"] > 0  # Still shows technical score for reference
    assert js_out["diagFailClosed"]["verdictCode"] == "INCOMPLETE_DATA"
    assert js_out["diagFailClosed"]["canBuy"] is False
    assert js_out["diagNonMainBoardSector"]["verdictCode"] == "WATCH_ONLY"
    assert js_out["diagNonMainBoardSector"]["canBuy"] is False
    assert js_out["diagHeld"]["holdingCheck"] is not None
    assert js_out["diagHeld"]["holdingCheck"]["shares"] == 200


def test_review_fixes_diagnose_stale_date_pending_orders_midday_deepbear_and_parsers() -> None:
    """RED->GREEN regression tests for all Critical & Important review findings on diagnose engine & parser."""
    account_cfg = load_account_config()
    diagnose_js_url = (REPO_ROOT / "site" / "js" / "diagnose.js").resolve().as_uri()
    js_out = _run_node(
        f"""
        import * as eng from {json.dumps(ENGINE_JS_URL)};
        import * as diagMod from {json.dumps(diagnose_js_url)};
        const inp = JSON.parse(await new Response(process.stdin).text());

        // 1. Critical #1: Stale marketContext.targetTradeDate (2026-12-24) with live quote on 2026-12-25
        // MUST keep 2026-12-24 bar in prior closes (NOT drop it!) and surface date-mismatch warning hint
        const bars = [];
        for (let i = 0; i < 65; i++) {{
          const dayNum = i + 1;
          const m = dayNum <= 30 ? "10" : dayNum <= 60 ? "11" : "12";
          const d = dayNum <= 30 ? dayNum : dayNum <= 60 ? dayNum - 30 : dayNum - 60;
          bars.push({{
            date: `2026-${{m}}-${{String(d).padStart(2, "0")}}`,
            open: 10.0, high: 10.2, low: 9.8, close: 10.0, amount_yuan: 2.0e8,
          }});
        }}
        // Put a distinct bar on 2026-12-24 (close = 20.0, high10 jumps from 10.0 to 20.0!)
        bars.push({{ date: "2026-12-24", open: 19.5, high: 20.2, low: 19.4, close: 20.0, amount_yuan: 2.0e8 }});
        const staleCtxStock = {{
          code: "600584", name: "测试股",
          price: 20.50, prev_close: 20.00, open: 20.10, high: 20.60, low: 20.00,
          pct_chg: 2.5, volume_lots: 120000, amount_yuan: 3.2e8, turnover_rate_pct: 6.5,
          main_net_inflow_yuan: 2.0e7, suspended: false, list_date: "2020-01-01",
          quote_time_bj: "2026-12-25 14:35:00", is_closed: false,
          bars,
          board: {{ board_code: "BK0917", board_name: "半导体", stage: "走强", in_live_pool: true, main_rank: 1 }},
          lhb: null,
          risk: {{ passed: true, reasons: [] }},
          dataStatus: {{ quote: {{ ok: true }}, kline: {{ ok: true }}, riskAnn: {{ ok: true }}, riskUnlock: {{ ok: true }}, riskPreloss: {{ ok: true }}, lhb: {{ ok: true }}, board: {{ ok: true }} }},
        }};
        const resStaleDate = eng.diagnoseSingleStock({{
          stockData: staleCtxStock,
          mode: "close",
          marketContext: {{
            targetTradeDate: "2026-12-24",
            marketRegime: {{ regime: "attack", regime_code: 2, above_count: 3, total_count: 4, deep_bear_active: false, required_above: 2 }},
            sentiment: {{ applicable: true, score: 65, metrics: {{}} }},
          }},
          localAccount: null,
          userSettings: {{}},
        }});

        // 2. Important #1: Same-day pending BUY order reserves cash, slot, and blocks same-board/same-code
        let acctPending = eng.initLocalAccount(10000, "2026-12-25");
        acctPending = eng.queuePendingOrder(acctPending, {{
          tradeDate: "2026-12-25", side: "BUY", code: "600999", name: "已挂单股",
          boardCode: "BK0917", boardName: "半导体", shares: 300, refPrice: 20.0, sourceSlot: "midday",
        }});
        const resSameBoardPending = eng.diagnoseSingleStock({{
          stockData: staleCtxStock,
          mode: "close",
          marketContext: {{
            targetTradeDate: "2026-12-25",
            marketRegime: {{ regime: "attack", regime_code: 2, above_count: 3, total_count: 4, deep_bear_active: false, required_above: 2 }},
            sentiment: {{ applicable: true, score: 65, metrics: {{}} }},
          }},
          localAccount: acctPending,
          userSettings: {{}},
        }});

        // 3. Important #7: Midday retreat holdingCheck must NOT false-trigger when stock is green & above VWAP,
        //    and MUST trigger when stock is red or below VWAP
        let acctHold = eng.initLocalAccount(20000, "2026-12-25");
        acctHold = eng.applyManualBuy(acctHold, {{ code: "600584", name: "测试股", shares: 200, price: 19.0, stopLoss: 18.0, buyDate: "2026-12-20" }}, inp.account_cfg.fees);
        const retreatGreen = eng.diagnoseSingleStock({{
          stockData: {{
            ...staleCtxStock,
            price: 20.80, prev_close: 20.00, open: 20.20, high: 20.90, low: 20.10, pct_chg: 4.0,
            volume_lots: 50000, amount_yuan: 102000000, // VWAP = 20.40 < 20.80, green +4%
            board: {{ board_code: "BK0917", board_name: "半导体", stage: "退潮", in_live_pool: true, main_rank: 1 }},
          }},
          mode: "midday",
          marketContext: {{
            targetTradeDate: "2026-12-25",
            marketRegime: {{ regime: "caution", regime_code: 1, above_count: 2, total_count: 4, deep_bear_active: true, required_above: 3 }},
            sentiment: {{ applicable: true, score: 62, metrics: {{ zb_rate_pct: 20, vol_ratio_20d: 1.1 }} }},
          }},
          localAccount: acctHold,
          userSettings: {{}},
        }});
        const retreatRed = eng.diagnoseSingleStock({{
          stockData: {{
            ...staleCtxStock,
            price: 19.60, prev_close: 20.00, open: 20.00, high: 20.10, low: 19.50, pct_chg: -2.0,
            volume_lots: 50000, amount_yuan: 99000000,
            board: {{ board_code: "BK0917", board_name: "半导体", stage: "退潮", in_live_pool: true, main_rank: 1 }},
          }},
          mode: "midday",
          marketContext: {{
            targetTradeDate: "2026-12-25",
            marketRegime: {{ regime: "caution", regime_code: 1, above_count: 2, total_count: 4, deep_bear_active: true, required_above: 3 }},
            sentiment: {{ applicable: true, score: 62, metrics: {{ zb_rate_pct: 20, vol_ratio_20d: 1.1 }} }},
          }},
          localAccount: acctHold,
          userSettings: {{}},
        }});

        // 4. Important #2 & #6 & Minor #1: diagnose.js null/""/"-" coercion, BSE 920xxx secid, weekend isClosed
        const parsedNulls = diagMod.parseEmStockQuotePayload({{
          data: {{
            f57: "600584", f58: "长电科技", f59: 2,
            f43: 2100, f44: 2120, f45: 2010, f46: 2020, f60: 2000,
            f47: 50000, f48: 103000000, f137: null, f168: "", f170: "-", f86: null, f127: "半导体", f189: 20030603, f292: 2,
          }},
        }}, "600584", new Date("2026-12-27T02:00:00Z")); // Sunday 10:00 Beijing time, missing f86 -> MUST be is_closed=true!
        const bseSecid = diagMod.stockToEmSecid("920001");

        console.log(JSON.stringify({{ resStaleDate, resSameBoardPending, retreatGreen, retreatRed, parsedNulls, bseSecid }}));
        """,
        {"account_cfg": account_cfg},
    )

    # Critical #1: 2026-12-24 bar (close=20.0) MUST be included -> high10 == 20.0 (not 10.0!)
    assert js_out["resStaleDate"]["technicals"]["high10"] == 20.0
    assert any("云端大盘" in w["label"] or "2026-12-24" in w["detail"] for w in js_out["resStaleDate"]["warningHints"])

    # Important #1: same-board pending BUY MUST block sizing
    assert js_out["resSameBoardPending"]["sizing"]["eligible"] is False
    assert "同板块" in js_out["resSameBoardPending"]["sizing"]["reason"]

    # Important #7 + deep_bear_active: green above-VWAP holding must NOT trigger midday retreat sell; red MUST trigger
    assert not any("退潮" in tr for tr in js_out["retreatGreen"]["holdingCheck"]["sellTriggers"])
    assert any("退潮" in tr for tr in js_out["retreatRed"]["holdingCheck"]["sellTriggers"])
    assert any("深熊强化" in g["detail"] for g in js_out["retreatGreen"]["gateChecks"])

    # Important #2 & #6 & Minor #1
    pn = js_out["parsedNulls"]
    assert pn["main_net_inflow_yuan"] is None
    assert pn["pct_chg"] == pytest.approx(5.0, abs=1e-2)  # fallback (21-20)/20*100, NOT 0!
    assert pn["is_closed"] is True  # missing f86 / Sunday MUST NOT extrapolate!
    assert js_out["bseSecid"] == "0.920001"


def test_stock_name_search_and_resolution_js() -> None:
    """RED->GREEN unit tests for stock name / pinyin / code autocomplete and query resolution."""
    diagnose_js_url = (REPO_ROOT / "site" / "js" / "diagnose.js").resolve().as_uri()
    real_idx_path = REPO_ROOT / "site" / "data" / "stocks_index.json"
    real_idx = json.loads(real_idx_path.read_text(encoding="utf-8"))

    js_out = _run_node(
        f"""
        import fs from "node:fs";
        import * as diagMod from {json.dumps(diagnose_js_url)};
        const inp = JSON.parse(fs.readFileSync(0, "utf-8"));

        const boardTags = {{
          shMain: diagMod.getStockBoardTag("600584"),
          szMain: diagMod.getStockBoardTag("000001"),
          chinext: diagMod.getStockBoardTag("300750"),
          star: diagMod.getStockBoardTag("688981"),
          bse: diagMod.getStockBoardTag("920992"),
        }};

        const miniIdx = [
          ["300001", "特锐德", "trd"],
          ["600584", "长电科技", "cdkj"],
          ["300750", "宁德时代", "ndsd"],
          ["600519", "贵州茅台", "gzmt"],
          ["000002", "万科A", "wka"],
          ["300999", "科技测试", "kjcs"],
          ["600999", "科技测试", "kjcs"],
        ];

        const byName = diagMod.searchStockIndex("长电", miniIdx, {{ limit: 5 }});
        const byPinyin = diagMod.searchStockIndex("GZMT", miniIdx, {{ limit: 5 }});
        const byCodePrefix = diagMod.searchStockIndex("6005", miniIdx, {{ limit: 5 }});
        const byFullWidth = diagMod.searchStockIndex(" 万 科Ａ ", miniIdx, {{ limit: 5 }});
        const tieBreak = diagMod.searchStockIndex("科技测试", miniIdx, {{ limit: 5 }});
        const fromExtraOnly = diagMod.searchStockIndex("盛和", [], {{
          extraItems: [{{ code: "600392", name: "盛和资源" }}],
          limit: 5,
        }});

        const realItems = inp.real_items;
        const resolved = {{
          codeDirect: await diagMod.resolveStockQuery("SH600584", {{ indexItems: realItems, allowRemote: false }}),
          nameExact: await diagMod.resolveStockQuery("长电科技", {{ indexItems: realItems, allowRemote: false }}),
          nameSub: await diagMod.resolveStockQuery("茅台", {{ indexItems: realItems, allowRemote: false }}),
          pinyinExact: await diagMod.resolveStockQuery("cdkj", {{ indexItems: realItems, allowRemote: false }}),
          pzhPinyin: await diagMod.resolveStockQuery("pzh", {{ indexItems: realItems, allowRemote: false }}),
          chinextName: await diagMod.resolveStockQuery("宁德时代", {{ indexItems: realItems, allowRemote: false }}),
          missing: await diagMod.resolveStockQuery("不存在的股票xyz", {{ indexItems: realItems, allowRemote: false }}),
        }};

        console.log(JSON.stringify({{
          boardTags, byName, byPinyin, byCodePrefix, byFullWidth, tieBreak, fromExtraOnly, resolved,
        }}));
        """,
        {"real_items": real_idx["items"]},
    )

    assert js_out["boardTags"]["shMain"] == {"label": "沪主板", "allowed": True, "assetType": "stock"}
    assert js_out["boardTags"]["szMain"] == {"label": "深主板", "allowed": True, "assetType": "stock"}
    assert js_out["boardTags"]["chinext"] == {"label": "创业板", "allowed": False, "assetType": "stock"}
    assert js_out["boardTags"]["star"] == {"label": "科创板", "allowed": False, "assetType": "stock"}
    assert js_out["boardTags"]["bse"] == {"label": "北交所", "allowed": False, "assetType": "stock"}

    assert js_out["byName"][0]["code"] == "600584"
    assert js_out["byPinyin"][0]["code"] == "600519"
    assert [x["code"] for x in js_out["byCodePrefix"]] == ["600519", "600584"]
    assert js_out["byFullWidth"][0]["code"] == "000002"
    # Main Board 600999 MUST rank ahead of ChiNext 300999 on exact name tie
    assert js_out["tieBreak"][0]["code"] == "600999"
    assert js_out["fromExtraOnly"][0]["code"] == "600392"

    r = js_out["resolved"]
    assert r["codeDirect"]["code"] == "600584"
    assert r["nameExact"]["code"] == "600584"
    assert r["nameSub"]["code"] == "600519"
    assert r["pinyinExact"]["code"] == "600584"
    assert r["pzhPinyin"]["code"] == "600436"
    assert r["chinextName"]["code"] == "300750"
    assert r["missing"] is None


def test_etf_quant_model_parity_and_diagnose() -> None:
    """Strict Python <-> JS parity for ETF classification, 3-decimal limits, exempt fees, ETF scoring, and diagnoseSingleStock."""
    from ashare.engine.screener import (
        build_etf_fees_cfg,
        calc_buy_fee,
        calc_sell_fee,
        compute_intraday_microstructure,
        score_etf_close,
        score_etf_midday,
    )
    from ashare.sources.market import (
        calc_limit_prices,
        is_cash_or_bond_etf,
        is_etf_20pct,
        is_etf_code,
    )

    account_cfg = load_account_config()
    etf_fees = build_etf_fees_cfg(account_cfg["fees"])
    assert etf_fees["sell_stamp_duty_rate"] == 0.0
    assert etf_fees["transfer_fee_rate"] == 0.0

    code_checks = ["510300", "511880", "512480", "520500", "551000", "563300", "588000", "158000", "159915", "519001", "600584"]
    py_is_etf = [is_etf_code(c) for c in code_checks]
    cash_checks = [
        ("511880", "银华日利ETF"),
        ("511010", "国债ETF国泰"),
        ("551000", "科创债ETF博时"),
        ("159001", "货币ETF"),
        ("159335", "央企科创ETF融通"),
        ("159295", "创业综指ETF西部利得"),
        ("159808", "创100ETF融通"),
        ("159814", "创业大盘ETF西部利得"),
        ("510300", "沪深300ETF华泰柏瑞"),
        ("588000", "科创50ETF华夏"),
        ("159915", "创业板ETF易方达"),
    ]
    py_is_cash = [is_cash_or_bond_etf(c, n) for c, n in cash_checks]
    py_is_20 = [is_etf_20pct(c, n) for c, n in cash_checks]
    # Explicit domain assertions (Review Important #1)
    assert py_is_20 == [False, False, False, False, False, True, True, True, False, True, True]

    limit_cases = [
        (4.006, "510300", "沪深300ETF华泰柏瑞"),
        (1.336, "588000", "科创50ETF华夏"),
        (2.255, "159915", "创业板ETF易方达"),
        (20.00, "600584", "长电科技"),
    ]
    py_limits = [list(calc_limit_prices(pc, c, name=n)) for pc, c, n in limit_cases]
    py_buy_fee = calc_buy_fee(5000.0, etf_fees)
    py_sell_fee = calc_sell_fee(5000.0, etf_fees)

    etf_score_strong = {
        "close": 1.235, "ma5": 1.210, "ma10": 1.180, "ma20": 1.120,
        "high10_close": 1.225, "vol_ratio_5d": 1.45,
        "avg5d_turnover_yuan": 3.2e8, "amount_yuan": 4.6e8,
        "main_net_inflow_yuan": 3.5e7,
    }
    etf_score_weak = {
        "close": 3.978, "ma5": 4.020, "ma10": 4.050, "ma20": 4.080,
        "high10_close": 4.150, "vol_ratio_5d": 0.65,
        "avg5d_turnover_yuan": 3.8e9, "amount_yuan": 2.5e9,
        "main_net_inflow_yuan": -5.3e8,
    }
    etf_quote_midday = {
        "price": 1.235, "prev_close": 1.195, "open": 1.205, "high": 1.240, "low": 1.200,
        "volume_lots": 3700000, "amount_yuan": 4.52e8, "pct_chg": 3.35,
    }
    py_ms = compute_intraday_microstructure(etf_quote_midday)
    py_close_strong = score_etf_close(**etf_score_strong)
    py_close_weak = score_etf_close(**etf_score_weak)
    py_midday_strong = score_etf_midday(**etf_score_strong, microstructure=py_ms)

    js_out = _run_node(
        f"""
        import fs from "node:fs";
        import * as eng from {json.dumps(ENGINE_JS_URL)};
        const inp = JSON.parse(fs.readFileSync(0, "utf-8"));

        const isEtf = inp.code_checks.map(c => eng.isEtfCode(c));
        const isCash = inp.cash_checks.map(([c, n]) => eng.isCashOrBondEtf(c, n));
        const is20 = inp.cash_checks.map(([c, n]) => eng.isEtf20Pct(c, n));
        const limits = inp.limit_cases.map(([pc, c, n]) => {{
          const r = eng.calcLimitPrices(pc, c, false, "", "2026-07-06", n);
          return [r.limitDown, r.limitUp];
        }});
        const etfFees = eng.buildEtfFeesCfg(inp.account_cfg.fees);
        const buyFee = eng.calcBuyFee(5000.0, etfFees);
        const sellFee = eng.calcSellFee(5000.0, etfFees);
        const ms = eng.computeIntradayMicrostructure(inp.etf_quote_midday);
        const closeStrong = eng.scoreEtfClose(inp.etf_score_strong);
        const closeWeak = eng.scoreEtfClose(inp.etf_score_weak);
        const middayStrong = eng.scoreEtfMidday({{ ...inp.etf_score_strong, microstructure: ms }});

        // Full diagnoseSingleStock ETF scenarios
        const etfBars = Array.from({{ length: 70 }}, (_, i) => ({{
          date: `2026-09-${{String((i % 28) + 1).padStart(2, "0")}}`,
          open: 1.050 + i * 0.0025,
          high: 1.060 + i * 0.0025,
          low: 1.040 + i * 0.0025,
          close: 1.052 + i * 0.0025,
          amount_yuan: 3.2e8,
        }}));
        const baseMarket = {{
          targetTradeDate: "2026-12-25",
          marketRegime: {{ regime: "attack", regime_code: 2, above_count: 3, total_count: 4, deep_bear_active: false, required_above: 2 }},
          sentiment: {{ applicable: true, score: 66, metrics: {{ zb_rate_pct: 18.0, vol_ratio_20d: 1.15 }} }},
        }};
        const userAcct = eng.initLocalAccount(5000, "2026-12-25");
        const goodEtf = {{
          code: "512480", name: "半导体ETF国联安",
          price: 1.235, prev_close: 1.195, open: 1.205, high: 1.240, low: 1.200,
          pct_chg: 3.35, volume_lots: 3700000, amount_yuan: 4.52e8, turnover_rate_pct: 0.90,
          main_net_inflow_yuan: 3.5e7, suspended: false, list_date: "2019-06-12",
          quote_time_bj: "2026-12-25 14:35:00", is_closed: false,
          price_decimals: 3, limit_up: 1.315, limit_down: 1.076,
          bars: etfBars,
          board: {{ board_code: "", board_name: "沪市股票/主题ETF", stage: "ETF专属口径", in_live_pool: true, main_rank: 99 }},
          lhb: null,
          risk: {{ passed: true, reasons: [] }},
          dataStatus: {{
            quote: {{ ok: true }}, kline: {{ ok: true }},
            riskAnn: {{ ok: true, source: "etf_na" }}, riskUnlock: {{ ok: true, source: "etf_na" }},
            riskPreloss: {{ ok: true, source: "etf_na" }}, lhb: {{ ok: true, source: "etf_na" }}, board: {{ ok: true, source: "etf_na" }},
          }},
        }};

        const diagEtfBuy = eng.diagnoseSingleStock({{
          stockData: goodEtf, mode: "close", marketContext: baseMarket, localAccount: userAcct,
          userSettings: {{ commissionMin: 0 }},
        }});
        const diagEtfBuyMin5 = eng.diagnoseSingleStock({{
          stockData: goodEtf, mode: "close", marketContext: baseMarket, localAccount: userAcct,
          userSettings: {{ commissionMin: 5 }},
        }});
        const diagEtfMidday = eng.diagnoseSingleStock({{
          stockData: goodEtf, mode: "midday", marketContext: baseMarket, localAccount: userAcct,
          userSettings: {{ commissionMin: 0 }},
        }});
        const diagStar20 = eng.diagnoseSingleStock({{
          stockData: {{ ...goodEtf, code: "588000", name: "科创50ETF华夏", price: 1.309, prev_close: 1.336, limit_up: 1.603, limit_down: 1.069 }},
          mode: "close", marketContext: baseMarket, localAccount: userAcct, userSettings: {{}},
        }});
        const diagChiNext20Fallback = eng.diagnoseSingleStock({{
          stockData: {{ ...goodEtf, code: "159915", name: "创业板ETF易方达", price: 2.206, prev_close: 2.255, limit_up: 0, limit_down: 0 }},
          mode: "close", marketContext: baseMarket, localAccount: userAcct, userSettings: {{}},
        }});
        const diagMiniIlliquid = eng.diagnoseSingleStock({{
          stockData: {{ ...goodEtf, bars: etfBars.map(b => ({{ ...b, amount_yuan: 2.0e7 }})) }},
          mode: "close", marketContext: baseMarket, localAccount: userAcct, userSettings: {{}},
        }});
        const diagMoneyEtf = eng.diagnoseSingleStock({{
          stockData: {{ ...goodEtf, code: "511880", name: "银华日利ETF", price: 101.090, prev_close: 101.076 }},
          mode: "close", marketContext: baseMarket, localAccount: userAcct, userSettings: {{}},
        }});
        const diagBondEtf = eng.diagnoseSingleStock({{
          stockData: {{ ...goodEtf, code: "551000", name: "科创债ETF博时", price: 102.080, prev_close: 102.239 }},
          mode: "close", marketContext: baseMarket, localAccount: userAcct, userSettings: {{}},
        }});

        console.log(JSON.stringify({{
          isEtf, isCash, is20, limits, etfFees, buyFee, sellFee,
          closeStrong, closeWeak, middayStrong,
          diagEtfBuy, diagEtfBuyMin5, diagEtfMidday, diagStar20, diagChiNext20Fallback, diagMiniIlliquid, diagMoneyEtf, diagBondEtf,
        }}));
        """,
        {
            "code_checks": code_checks,
            "cash_checks": cash_checks,
            "limit_cases": limit_cases,
            "account_cfg": account_cfg,
            "etf_score_strong": etf_score_strong,
            "etf_score_weak": etf_score_weak,
            "etf_quote_midday": etf_quote_midday,
        },
    )

    assert js_out["isEtf"] == py_is_etf
    assert js_out["isCash"] == py_is_cash
    assert js_out["is20"] == py_is_20
    assert js_out["limits"] == py_limits
    assert js_out["limits"][0] == [3.605, 4.407]
    assert js_out["limits"][1] == [1.069, 1.603]
    assert js_out["limits"][2] == [1.804, 2.706]
    assert js_out["limits"][3] == [18.0, 22.0]
    assert js_out["buyFee"] == py_buy_fee
    assert js_out["sellFee"] == py_sell_fee
    assert js_out["sellFee"]["stamp_duty"] == 0.0
    assert js_out["sellFee"]["transfer_fee"] == 0.0
    assert js_out["closeStrong"] == py_close_strong
    assert js_out["closeWeak"] == py_close_weak
    assert js_out["middayStrong"] == py_midday_strong
    assert py_close_strong["score"] >= 72.0
    assert py_close_weak["score"] < 40.0
    assert py_midday_strong["score"] >= 76.0

    # Full ETF diagnose scenarios
    buy = js_out["diagEtfBuy"]
    assert buy["assetType"] == "etf"
    assert buy["priceDecimals"] == 3
    assert buy["verdictCode"] == "BUY_QUALIFIED"
    assert buy["canBuy"] is True
    assert buy["levels"]["ref_price"] == 1.235
    assert buy["levels"]["limit_up"] == 1.315
    assert buy["sizing"]["eligible"] is True
    assert buy["sizing"]["shares"] >= 100
    assert buy["sizing"]["rt_fee_pct"] < 0.0012  # free-5 & zero stamp duty -> ~0.10% roundtrip
    # Default min-5 commission on 5000 RMB 2-slot 65% cap (~3211 RMB ETF = 10 RMB roundtrip ~0.31%), strictly lower than stock w/ stamp duty
    assert js_out["diagEtfBuyMin5"]["sizing"]["eligible"] is True
    assert 0.0028 < js_out["diagEtfBuyMin5"]["sizing"]["rt_fee_pct"] < 0.0035

    assert js_out["diagEtfMidday"]["assetType"] == "etf"
    assert js_out["diagEtfMidday"]["scoreThreshold"] == 76
    assert js_out["diagEtfMidday"]["scoreBreakdown"][0]["label"] == "早盘分时防骗炮"

    assert js_out["diagStar20"]["levels"]["limit_up"] == 1.603
    assert js_out["diagStar20"]["limitPct"] == 20
    assert js_out["diagChiNext20Fallback"]["levels"]["limit_up"] == 2.706
    assert js_out["diagChiNext20Fallback"]["limitPct"] == 20

    assert js_out["diagMiniIlliquid"]["verdictCode"] == "BLOCKED_REDLINE"
    assert js_out["diagMiniIlliquid"]["canBuy"] is False
    assert js_out["diagMoneyEtf"]["verdictCode"] == "ETF_NON_EQUITY"
    assert js_out["diagMoneyEtf"]["canBuy"] is False
    assert js_out["diagMoneyEtf"]["score"] == 0
    assert js_out["diagMoneyEtf"]["scoreBreakdown"] == []
    assert js_out["diagMoneyEtf"]["sizing"]["eligible"] is False
    assert js_out["diagBondEtf"]["verdictCode"] == "ETF_NON_EQUITY"
    assert js_out["diagBondEtf"]["canBuy"] is False
    assert js_out["diagBondEtf"]["limitPct"] == 10
    assert js_out["diagBondEtf"]["score"] == 0
    assert js_out["diagBondEtf"]["sizing"]["eligible"] is False


def test_etf_search_autocomplete_and_3dec_quote_parsers_js() -> None:
    """RED->GREEN tests for ETF search (name/pinyin/code), ETF board tags, and 3-decimal EM/Tencent quote parsers."""
    diagnose_js_url = (REPO_ROOT / "site" / "js" / "diagnose.js").resolve().as_uri()
    real_idx_path = REPO_ROOT / "site" / "data" / "stocks_index.json"
    real_idx = json.loads(real_idx_path.read_text(encoding="utf-8"))

    js_out = _run_node(
        f"""
        import fs from "node:fs";
        import * as diagMod from {json.dumps(diagnose_js_url)};
        const inp = JSON.parse(fs.readFileSync(0, "utf-8"));
        const realItems = inp.real_items;

        const etfTags = {{
          hs300: diagMod.getStockBoardTag("510300"),
          star50: diagMod.getStockBoardTag("588000"),
          hk520: diagMod.getStockBoardTag("520500"),
          cyb159: diagMod.getStockBoardTag("159915"),
          sz158: diagMod.getStockBoardTag("158000"),
        }};

        const searchHs300 = diagMod.searchStockIndex("沪深300ETF", realItems, {{ limit: 8 }});
        const searchSemi = diagMod.searchStockIndex("半导体ETF", realItems, {{ limit: 8 }});
        const searchKc50 = diagMod.searchStockIndex("kc50", realItems, {{ limit: 8 }});
        const search520 = diagMod.searchStockIndex("恒生创新药ETF", realItems, {{ limit: 8 }});
        const resolvedHs300 = await diagMod.resolveStockQuery("沪深300ETF华泰柏瑞", {{ indexItems: realItems, allowRemote: false }});
        const resolved510300 = await diagMod.resolveStockQuery("SH510300", {{ indexItems: realItems, allowRemote: false }});

        const emParsed = diagMod.parseEmStockQuotePayload({{
          data: {{
            f57: "510300", f58: "沪深300ETF华泰柏瑞", f59: 3,
            f43: 3978, f44: 4026, f45: 3978, f46: 4002, f60: 4006,
            f51: 4407, f52: 3605, f47: 9364673, f48: 3743613571.0,
            f137: -537803200.0, f168: 138, f170: -70, f86: 1798186299, f127: "", f189: 20120528, f292: 13,
          }},
        }}, "510300");

        const txSampleParts = new Array(52).fill("");
        txSampleParts[0] = "1";
        txSampleParts[1] = "沪深300ETF华泰柏瑞";
        txSampleParts[2] = "510300";
        txSampleParts[3] = "3.978";
        txSampleParts[4] = "4.006";
        txSampleParts[5] = "4.002";
        txSampleParts[6] = "9364673";
        txSampleParts[30] = "20261225161439";
        txSampleParts[32] = "-0.70";
        txSampleParts[33] = "4.026";
        txSampleParts[34] = "3.978";
        txSampleParts[37] = "374361";
        txSampleParts[38] = "1.37";
        txSampleParts[47] = "4.407";
        txSampleParts[48] = "3.605";
        const txRaw = `v_sh510300="${{txSampleParts.join("~")}}";`;
        const txParsed = diagMod.parseTxStockQuoteRaw(txRaw, "510300");

        console.log(JSON.stringify({{
          etfTags, searchHs300, searchSemi, searchKc50, search520, resolvedHs300, resolved510300, emParsed, txParsed,
        }}));
        """,
        {"real_items": real_idx["items"]},
    )

    assert js_out["etfTags"]["hs300"] == {"label": "沪ETF", "allowed": True, "assetType": "etf"}
    assert js_out["etfTags"]["star50"] == {"label": "沪ETF", "allowed": True, "assetType": "etf"}
    assert js_out["etfTags"]["hk520"] == {"label": "沪ETF", "allowed": True, "assetType": "etf"}
    assert js_out["etfTags"]["cyb159"] == {"label": "深ETF", "allowed": True, "assetType": "etf"}
    assert js_out["etfTags"]["sz158"] == {"label": "深ETF", "allowed": True, "assetType": "etf"}

    assert js_out["searchHs300"][0]["code"] == "510300" and js_out["searchHs300"][0]["assetType"] == "etf"
    assert js_out["searchSemi"][0]["code"] == "512480" and js_out["searchSemi"][0]["assetType"] == "etf"
    assert any(x["code"] == "588000" and x["assetType"] == "etf" for x in js_out["searchKc50"])
    assert any(x["code"] == "520500" and x["assetType"] == "etf" for x in js_out["search520"])
    assert js_out["resolvedHs300"]["code"] == "510300"
    assert js_out["resolved510300"]["code"] == "510300"

    assert js_out["emParsed"]["price"] == 3.978
    assert js_out["emParsed"]["limit_up"] == 4.407
    assert js_out["emParsed"]["limit_down"] == 3.605
    assert js_out["emParsed"]["price_decimals"] == 3

    assert js_out["txParsed"]["price"] == 3.978
    assert js_out["txParsed"]["prev_close"] == 4.006
    assert js_out["txParsed"]["limit_up"] == 4.407
    assert js_out["txParsed"]["limit_down"] == 3.605
    assert js_out["txParsed"]["price_decimals"] == 3









