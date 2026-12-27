"""Offline unit tests for public site JSON builder, error cards, 60-day pruning, and 15-day tracked symbols."""

from __future__ import annotations

import json
from pathlib import Path

from ashare.account.paper import init_public_track_state
from ashare.calendar import TradingCalendar
from ashare.config import load_settings
from ashare.site_builder import (
    collect_tracked_codes,
    publish_public_track_only,
    publish_slot_error,
    publish_slot_success,
)


def _sample_slot_payload(slot: str = "afterhours", target_date: str = "2026-12-25") -> dict:
    return {
        "slot": slot,
        "target_trade_date": target_date,
        "run_time_bj": f"{target_date} 20:30:00",
        "data_time": f"{target_date} 15:00:00",
        "delayed": False,
        "degraded_notes": [],
        "indices": {
            "000001": {"code": "000001", "name": "上证指数", "price": 3400.0, "prev_close": 3380.0, "pct_chg": 0.59},
            "000300": {"code": "000300", "name": "沪深300", "price": 4000.0, "prev_close": 3980.0, "pct_chg": 0.50},
            "399001": {"code": "399001", "name": "深证成指", "price": 11000.0, "prev_close": 10920.0, "pct_chg": 0.73},
            "399006": {"code": "399006", "name": "创业板指", "price": 2250.0, "prev_close": 2230.0, "pct_chg": 0.90},
            "000688": {"code": "000688", "name": "科创50", "price": 1020.0, "prev_close": 1005.0, "pct_chg": 1.49},
        },
        "sentiment": {
            "applicable": True,
            "score": 68.0,
            "label": "赚钱效应强（顺势做强）",
            "metrics": {
                "up_count": 3200,
                "down_count": 1500,
                "zt_count": 55,
                "dt_count": 4,
                "zb_count": 12,
                "max_lbc": 4,
                "sh_sz_turnover_yi": 12500.0,
                "est_full_day_turnover_yi": 12500.0,
                "vol_ratio_20d": 1.05,
            },
        },
        "drilled_boards": [
            {
                "board_type": "concept",
                "board_code": "BK0888",
                "board_name": "半导体设备",
                "rank": 1,
                "pct_chg": 3.8,
                "excess_pct": 3.21,
                "limit_up_count": 4,
                "turnover_ratio_5d": 1.45,
                "consecutive_days": 2,
                "stage": "走强",
                "strength_score": 86.0,
            }
        ],
        "retreat_boards": [],
        "candidates": [
            {
                "code": "600501",
                "name": "强势主板A",
                "board_code": "BK0888",
                "board_name": "半导体设备",
                "board_stage": "走强",
                "board_main_rank": 1,
                "price": 10.55,
                "ref_price": 10.55,
                "prev_close": 10.20,
                "pct_chg": 3.43,
                "ma5": 10.30,
                "score": 84.5,
                "limit_down": 9.18,
                "limit_up": 11.22,
                "headroom_to_limit": 0.0657,
                "max_buy_price": 10.71,
                "stop_loss": 10.20,
                "take_profit": 11.39,
                "abandon_rule": "14:50前超上限/封涨停/破5日线放弃",
                "reason": "半导体设备(走强)，板内主板第1名",
                "qualifies_public_rules": True,
                "rule_block_reasons": [],
            }
        ],
        "decision_gates": {
            "sentiment_ok": True,
            "buy_cutoff_hit": False,
            "sell_cutoff_hit": False,
            "blocked_reasons": [],
        },
        "auction_leaders": [],
        "etf_panel": {
            "ok": True,
            "items": [{"code": "588170", "name": "科创半导体ETF", "price": 0.702, "pct_chg": 1.25, "amount_yi": 8.5}],
        },
        "top_news": [{"title": "央行开展逆回购操作维护流动性合理充裕", "time_bj": f"{target_date} 18:00:00", "is_major": True}],
        "trades_today": [],
    }


def test_publish_slot_success_builds_all_public_json_within_size_budgets(tmp_path: Path) -> None:
    settings = load_settings()
    site_data = tmp_path / "site_data"
    snaps = tmp_path / "snapshots"
    pt_state = init_public_track_state(as_of_date="2026-12-25")
    ver = {"verified": False, "tag": "【未验证】", "earliest_date": "", "span_days": 0, "snapshot_days": 0}

    eod = {
        "trade_date": "2026-12-25",
        "quotes_by_code": {
            "600501": {
                "open": 10.3,
                "high": 10.7,
                "low": 10.25,
                "close": 10.55,
                "prev_close": 10.20,
                "limit_down": 9.18,
                "limit_up": 11.22,
                "suspended": False,
                "corporate_actions": [],
            }
        },
        "zt_codes": ["600111"],
        "boards_by_code": {"BK0888": {"board_name": "半导体设备", "stage": "走强", "in_top20": True, "excess_pct": 3.21}},
        "benchmark_closes": {"000001": 3400.0, "000300": 4000.0, "399001": 11000.0, "399006": 2250.0, "000688": 1020.0},
        "benchmark_prev_closes": {"000001": 3380.0, "000300": 3980.0, "399001": 10920.0, "399006": 2230.0, "000688": 1005.0},
    }
    tracked = {
        "as_of_date": "2026-12-25",
        "latest_eod_date": "2026-12-25",
        "is_closed": True,
        "quotes_by_code": eod["quotes_by_code"],
        "boards_by_code": eod["boards_by_code"],
    }

    written = publish_slot_success(
        site_data_dir=site_data,
        snapshots_dir=snaps,
        slot="afterhours",
        target_trade_date="2026-12-25",
        run_time_bj="2026-12-25 20:30:00",
        slot_payload=_sample_slot_payload("afterhours", "2026-12-25"),
        public_track_state=pt_state,
        public_track_nav_rows=[],  # Review Focus #3: Day-0 empty nav_history must render cleanly
        public_track_trades=[],
        tracked_quotes=tracked,
        eod_settlement=eod,
        verification_status=ver,
        calendar_renewal_warning="",
        settings_cfg=settings,
    )

    assert (site_data / "manifest.json").stat().st_size < 3 * 1024
    assert (site_data / "latest.json").stat().st_size < 50 * 1024
    assert (site_data / "today_feed.json").stat().st_size < 80 * 1024
    assert (site_data / "public_track.json").stat().st_size < 40 * 1024
    assert (site_data / "tracked_quotes.json").stat().st_size < 15 * 1024
    hist_fp = site_data / "history" / "2026-12-25.json"
    assert hist_fp.exists() and hist_fp.stat().st_size < 45 * 1024

    manifest = json.loads((site_data / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["latest_status"] == "ok"
    assert manifest["active_alert"] is None
    assert manifest["verification"]["span_days"] == 0
    assert "2026-12-25" in manifest["available_dates"]
    assert "2026-12-25" in manifest["settled_dates"]

    hist = json.loads(hist_fp.read_text(encoding="utf-8"))
    assert hist["eod_settlement"]["zt_codes"] == ["600111"]
    assert "600501" in hist["eod_settlement"]["quotes_by_code"]
    assert set(hist["eod_settlement"]["benchmark_closes"].keys()) == {"000001", "000300", "399001", "399006", "000688"}
    assert "manifest" in written

    pt_only = publish_public_track_only(
        site_data_dir=site_data,
        public_track_state=pt_state,
        public_track_nav_rows=[],
        public_track_trades=[],
        settings_cfg=settings,
    )
    assert pt_only.exists()


def test_publish_slot_error_sets_active_alert_without_overwriting_history(tmp_path: Path) -> None:
    settings = load_settings()
    site_data = tmp_path / "site_data"
    snaps = tmp_path / "snapshots"
    pt_state = init_public_track_state(as_of_date="2026-12-25")
    ver = {"verified": False, "tag": "【未验证】", "earliest_date": "2026-12-25", "span_days": 0, "snapshot_days": 1}

    # First publish a normal midday card
    publish_slot_success(
        site_data_dir=site_data,
        snapshots_dir=snaps,
        slot="midday",
        target_trade_date="2026-12-25",
        run_time_bj="2026-12-25 11:35:00",
        slot_payload=_sample_slot_payload("midday", "2026-12-25"),
        public_track_state=pt_state,
        public_track_nav_rows=[],
        public_track_trades=[],
        tracked_quotes=None,
        eod_settlement=None,
        verification_status=ver,
        calendar_renewal_warning="",
        settings_cfg=settings,
    )

    # Next, 14:30 fails with stale data -> publish [异常] error card
    publish_slot_error(
        site_data_dir=site_data,
        snapshots_dir=snaps,
        slot="close_decision",
        slot_label="14:30 尾盘决策",
        target_trade_date="2026-12-25",
        run_time_bj="2026-12-25 14:30:10",
        reason="STALE_DATA: 接口返回前一日旧数据",
        details="expected 2026-12-25 got 2026-12-24",
        verification_status=ver,
        calendar_renewal_warning="",
        settings_cfg=settings,
    )

    manifest = json.loads((site_data / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["latest_status"] == "error"
    assert manifest["active_alert"]["slot"] == "close_decision"
    assert "STALE_DATA" in manifest["active_alert"]["reason"]

    latest = json.loads((site_data / "latest.json").read_text(encoding="utf-8"))
    assert latest["status"] == "error"
    assert latest["candidates"] == []

    feed = json.loads((site_data / "today_feed.json").read_text(encoding="utf-8"))
    assert len(feed["items"]) == 2
    assert feed["items"][0]["status"] == "error" and feed["items"][0]["slot"] == "close_decision"
    assert feed["items"][1]["status"] == "ok" and feed["items"][1]["slot"] == "midday"


def test_history_prunes_beyond_60_days_and_collect_tracked_codes_15_day_window(tmp_path: Path) -> None:
    cal = TradingCalendar.load()
    settings = load_settings()
    site_data = tmp_path / "site_data"
    snaps = tmp_path / "snapshots"
    hist_dir = site_data / "history"
    hist_dir.mkdir(parents=True, exist_ok=True)

    # Seed 65 older history files
    days_65 = [d for d in cal._days if d <= "2026-12-25"][-65:]
    for d in days_65[:-1]:
        (hist_dir / f"{d}.json").write_text(json.dumps({"trade_date": d, "eod_settlement": None}), encoding="utf-8")

    pt_state = init_public_track_state(as_of_date="2026-12-25")
    pt_state["positions"].append({"code": "600999", "name": "活跃公开持仓"})

    # Seed 20 trading days of snapshots with distinct candidate codes
    days_20 = days_65[-20:]
    for idx, d in enumerate(days_20):
        sp = snaps / d / "close_decision.json"
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text(json.dumps({"candidates": [{"code": f"600{idx:03d}"}]}), encoding="utf-8")

    tracked_codes = collect_tracked_codes(snaps, pt_state, target_date="2026-12-25", cal=cal, lookback_trading_days=15)
    assert "600999" in tracked_codes  # Active public_track holding always included
    assert "600019" in tracked_codes  # Latest day inside 15-day window
    assert "600005" in tracked_codes  # Boundary day (15th trading day)
    assert "600000" not in tracked_codes  # 20 trading days ago -> excluded!

    publish_slot_success(
        site_data_dir=site_data,
        snapshots_dir=snaps,
        slot="afterhours",
        target_trade_date="2026-12-25",
        run_time_bj="2026-12-25 20:30:00",
        slot_payload=_sample_slot_payload("afterhours", "2026-12-25"),
        public_track_state=pt_state,
        public_track_nav_rows=[],
        public_track_trades=[],
        tracked_quotes=None,
        eod_settlement=None,
        verification_status={"verified": False, "tag": "【未验证】", "span_days": 0, "snapshot_days": 0},
        calendar_renewal_warning="",
        settings_cfg=settings,
    )
    remaining = sorted(p.stem for p in hist_dir.glob("*.json"))
    assert len(remaining) == 60
    assert remaining[-1] == "2026-12-25"
    assert days_65[0] not in remaining


def test_site_builder_exposes_market_regime_trailing_and_global_drawdown(tmp_path: Path) -> None:
    settings = load_settings()
    site_data = tmp_path / "site_data"
    snaps = tmp_path / "snapshots"
    pt_state = init_public_track_state(as_of_date="2026-12-25")
    pt_state["all_time_peak_unit_nav"] = 1.12
    pt_state["global_drawdown_pct"] = 0.107143
    pt_state["pause_trading_days"] = 4
    pt_state["pause_events_count"] = 1
    pt_state["resume_events_count"] = 0
    pt_state["positions"] = [
        {
            "code": "600501", "name": "强势主板A", "board_code": "BK0888", "board_name": "半导体设备",
            "buy_date": "2026-12-20", "avg_cost": 10.0, "last_close": 11.2,
            "peak_price": 11.5, "trailing_stage": "trailing_1",
            "stop_loss": 10.70, "take_profit": 0.0, "sellable": True, "pending_sell_rollover": False,
        }
    ]
    payload = _sample_slot_payload("close_decision", "2026-12-25")
    payload["market_regime"] = {"regime": "caution", "regime_code": 1, "above_count": 1, "total_count": 4, "label": "偏弱观望"}
    payload["decision_gates"]["market_ok"] = False
    payload["decision_gates"]["blocked_reasons"] = ["仅1/4核心指数站上20日线，偏弱观望不开新仓"]

    publish_slot_success(
        site_data_dir=site_data,
        snapshots_dir=snaps,
        slot="close_decision",
        target_trade_date="2026-12-25",
        run_time_bj="2026-12-25 14:30:00",
        slot_payload=payload,
        public_track_state=pt_state,
        public_track_nav_rows=[],
        public_track_trades=[],
        tracked_quotes=None,
        eod_settlement=None,
        verification_status={"verified": False, "tag": "【未验证】", "span_days": 0, "snapshot_days": 0},
        calendar_renewal_warning="",
        settings_cfg=settings,
    )
    latest = json.loads((site_data / "latest.json").read_text(encoding="utf-8"))
    assert latest["market_regime"]["regime"] == "caution"
    assert "不买" in latest["summary"]["title"]

    pt_json = json.loads((site_data / "public_track.json").read_text(encoding="utf-8"))
    assert pt_json["all_time_peak_unit_nav"] == 1.12
    assert pt_json["global_drawdown_pct"] == 10.71
    assert pt_json["pause_trading_days"] == 4
    assert pt_json["pause_events_count"] == 1
    assert pt_json["positions"][0]["peak_price"] == 11.5
    assert pt_json["positions"][0]["trailing_stage"] == "trailing_1"


def test_publish_news_feed_updates_manifest_without_touching_latest_or_today_feed(tmp_path: Path) -> None:
    from ashare.site_builder import publish_news_feed

    settings = load_settings()
    site_data = tmp_path / "site_data"
    snaps = tmp_path / "snapshots"
    pt_state = init_public_track_state(as_of_date="2026-12-25")

    payload = _sample_slot_payload("afterhours", "2026-12-25")
    payload["margin_info"] = {"ok": True, "trade_date": "2026-12-25", "rzye_yi": 18234.5, "rz_5d_pct": -0.88}
    payload["lhb_highlights"] = [
        {"code": "600501", "name": "强势主板A", "net_buy_yi": 1.25, "days_on_list": 1, "latest_date": "2026-12-25", "latest_reason": "涨幅偏离值达7%"},
    ]
    payload["news_summary"] = {
        "overall_score": 25, "overall_direction": "bullish", "overall_label": "偏多催化",
        "bullish_count": 1, "neutral_count": 0, "bearish_count": 0,
        "bullish_sectors": ["大金融"], "bearish_sectors": [],
        "market_impact_note": "消息面偏暖，盯紧开盘承接。",
    }
    payload["next_day_plan"] = {
        "stance": "守住空仓等企稳",
        "checks": [{"key": "regime", "label": "趋势门", "passed": False, "detail": "0/4站上20日线"}],
        "watch_points": ["竞价看跌停家数是否锐减"],
    }

    publish_slot_success(
        site_data_dir=site_data,
        snapshots_dir=snaps,
        slot="afterhours",
        target_trade_date="2026-12-25",
        run_time_bj="2026-12-25 20:30:00",
        slot_payload=payload,
        public_track_state=pt_state,
        public_track_nav_rows=[],
        public_track_trades=[],
        tracked_quotes=None,
        eod_settlement=None,
        verification_status={"verified": False, "tag": "【未验证】", "span_days": 0, "snapshot_days": 1},
        calendar_renewal_warning="",
        settings_cfg=settings,
    )

    latest_before = (site_data / "latest.json").read_text(encoding="utf-8")
    feed_before = (site_data / "today_feed.json").read_text(encoding="utf-8")
    latest_obj = json.loads(latest_before)
    assert latest_obj["lhb_highlights"][0]["code"] == "600501"
    assert latest_obj["margin_info"]["rzye_yi"] == 18234.5
    assert latest_obj["next_day_plan"]["stance"] == "守住空仓等企稳"
    assert latest_obj["news_summary"]["overall_score"] == 25
    assert (site_data / "news_feed.json").exists()

    # Weekend refresh updates ONLY news_feed.json and manifest.news_updated_at_bj
    weekend_bundle = {
        "items": [
            {
                "title": "央行宣布全面降准0.5个百分点",
                "summary": "释放长期流动性。",
                "time_bj": "2026-12-27 12:30:00",
                "source": "eastmoney",
                "is_major": True,
                "score": 68,
                "direction": "bullish",
                "direction_label": "利多",
                "impact_level": "强",
                "scope": "大盘宏观",
                "affected_sectors": ["大金融"],
                "matched_signals": ["全面降准"],
                "analysis_note": "命中全面降准信号，偏暖提振大盘风险偏好。",
            }
        ],
        "summary": {
            "overall_score": 68, "overall_direction": "bullish", "overall_label": "明显利多",
            "bullish_count": 1, "neutral_count": 0, "bearish_count": 0,
            "bullish_sectors": ["大金融"], "bearish_sectors": [],
            "market_impact_note": "最新消息面整体偏暖，下个交易日开盘盯紧承接。",
        },
    }
    nf_path = publish_news_feed(
        site_data_dir=site_data,
        news_bundle=weekend_bundle,
        updated_at_bj="2026-12-27 13:00:00",
        source="eastmoney",
        status="ok",
    )
    assert nf_path.exists()
    assert (site_data / "latest.json").read_text(encoding="utf-8") == latest_before
    assert (site_data / "today_feed.json").read_text(encoding="utf-8") == feed_before

    nf_doc = json.loads(nf_path.read_text(encoding="utf-8"))
    assert nf_doc["status"] == "ok"
    assert nf_doc["updated_at_bj"] == "2026-12-27 13:00:00"
    assert nf_doc["summary"]["overall_score"] == 68
    assert nf_doc["items"][0]["direction"] == "bullish"

    manifest = json.loads((site_data / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["news_updated_at_bj"] == "2026-12-27 13:00:00"
    assert manifest["news_status"] == "ok"
    assert manifest["latest_trade_date"] == "2026-12-25"
    assert manifest["latest_slot"] == "afterhours"

    # Important #2: degraded news fetch (news_ok=False) during a trading slot MUST NOT overwrite news_feed.json as ok
    bad_payload = _sample_slot_payload("midday", "2026-12-28")
    bad_payload["top_news"] = []
    bad_payload["news_feed_items"] = []
    bad_payload["news_summary"] = {"overall_score": 0, "overall_label": "暂无催化"}
    bad_payload["news_ok"] = False
    bad_payload["news_error"] = "快讯源超时"
    publish_slot_success(
        site_data_dir=site_data,
        snapshots_dir=snaps,
        slot="midday",
        target_trade_date="2026-12-28",
        run_time_bj="2026-12-28 11:35:00",
        slot_payload=bad_payload,
        public_track_state=pt_state,
        public_track_nav_rows=[],
        public_track_trades=[],
        tracked_quotes=None,
        eod_settlement=None,
        verification_status={"verified": False, "tag": "【未验证】", "span_days": 0, "snapshot_days": 1},
        calendar_renewal_warning="",
        settings_cfg=settings,
    )
    nf_after_fail = json.loads((site_data / "news_feed.json").read_text(encoding="utf-8"))
    assert nf_after_fail["status"] == "error"
    assert nf_after_fail["items"] == []
    m_after_fail = json.loads((site_data / "manifest.json").read_text(encoding="utf-8"))
    assert m_after_fail["news_status"] == "error"



