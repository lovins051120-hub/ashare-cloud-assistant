"""Offline unit tests for calendar.py, http_client.py, and etf.py."""

from __future__ import annotations

from datetime import date, datetime
from unittest.mock import MagicMock, patch

import pytest

from ashare.calendar import (
    SKIP_NON_TRADING_DAY,
    STALE_DATA,
    CalendarExpiredError,
    TradingCalendar,
    assert_fresh_trade_date,
    check_slot_schedule_gate,
    resolve_auto_slot,
)
from ashare.config import BEIJING_TZ
from ashare.sources.etf import fetch_star_etf_panel
from ashare.sources.http_client import REDACTED, HttpFetchError, HttpResult, fetch_text


def test_calendar_2027_full_coverage_and_official_holidays() -> None:
    cal = TradingCalendar.load()
    assert cal.max_day == "2027-12-31"

    days_2027 = [d for d in cal._days if d.startswith("2027-")]
    assert 240 <= len(days_2027) <= 246
    assert len(days_2027) == 243

    # No weekends anywhere in the calendar
    for d in cal._days:
        assert date.fromisoformat(d).weekday() < 5, f"Weekend found in calendar: {d}"

    # Verify 2027 official A-share holidays are non-trading days
    for holiday in (
        "2027-01-01",  # 元旦(周五)
        "2027-02-05",  # 除夕(周五)
        "2027-02-12",  # 春节
        "2027-04-05",  # 清明(周一)
        "2027-05-03",  # 劳动节
        "2027-05-05",  # 劳动节
        "2027-06-09",  # 端午(周三)
        "2027-09-15",  # 中秋(周三)
        "2027-10-01",  # 国庆(周五)
        "2027-10-07",  # 国庆(周四)
    ):
        assert cal.is_trading_day(holiday) is False

    # Verify reopening days are trading days
    for open_day in ("2027-01-04", "2027-02-15", "2027-04-06", "2027-05-06", "2027-06-10", "2027-09-16", "2027-10-08"):
        assert cal.is_trading_day(open_day) is True


def test_calendar_all_six_methods_raise_expired_beyond_max_day() -> None:
    cal = TradingCalendar.load()

    with pytest.raises(CalendarExpiredError):
        cal.is_trading_day("2028-01-03")
    with pytest.raises(CalendarExpiredError):
        cal.prev_trading_day("2028-01-03")
    # next_trading_day must raise on max_day itself (not IndexError) AND beyond max_day
    with pytest.raises(CalendarExpiredError):
        cal.next_trading_day("2027-12-31")
    with pytest.raises(CalendarExpiredError):
        cal.next_trading_day("2028-01-03")
    with pytest.raises(CalendarExpiredError):
        cal.latest_trading_day_on_or_before("2028-01-03")
    with pytest.raises(CalendarExpiredError):
        cal.trading_days_between("2027-12-01", "2028-01-03")
    with pytest.raises(CalendarExpiredError):
        cal.listed_trading_days("2020-01-01", "2028-01-03")


def test_calendar_min_day_listed_days_renewal_and_slot_gate() -> None:
    cal = TradingCalendar.load()

    with pytest.raises(ValueError):
        cal.is_trading_day("2020-01-02")
    with pytest.raises(ValueError):
        cal.next_trading_day("2020-01-02")

    # listed_trading_days edge cases
    assert cal.listed_trading_days("2020-01-01", "2026-12-25") == 999
    assert cal.listed_trading_days("2020-01-01", "2019-12-31") == 0
    assert cal.listed_trading_days("2026-12-25", "2026-12-24") == 0
    assert cal.listed_trading_days("2026-12-21", "2026-12-25") == 5
    assert cal.listed_trading_days("", "2026-12-25") is None

    # 30-day renewal warning
    assert cal.days_until_expiry("2027-12-10") == 21
    assert cal.needs_renewal_warning("2027-12-10") is True
    assert cal.needs_renewal_warning("2027-11-01") is False

    # Slot schedule gate validation
    with pytest.raises(ValueError):
        check_slot_schedule_gate("invalid_slot", cal)

    ok_holiday, td_holiday, reason_holiday = check_slot_schedule_gate(
        "close_decision", cal, now_dt=datetime(2027, 1, 1, 14, 30, tzinfo=BEIJING_TZ)
    )
    assert ok_holiday is False
    assert td_holiday == ""
    assert SKIP_NON_TRADING_DAY in reason_holiday

    ok_weekend, td_weekend, _ = check_slot_schedule_gate(
        "weekend", cal, now_dt=datetime(2027, 1, 3, 20, 0, tzinfo=BEIJING_TZ)
    )
    assert ok_weekend is True
    assert td_weekend == "2027-01-04"

    # Delayed Sunday weekend job crossing midnight into Monday pre-open MUST still target Monday (not Tuesday!)
    ok_wk_late, td_wk_late, _ = check_slot_schedule_gate(
        "weekend", cal, now_dt=datetime(2026, 12, 28, 1, 36, tzinfo=BEIJING_TZ)
    )
    assert ok_wk_late is True
    assert td_wk_late == "2026-12-28"

    # Friday after-hours weekend manual trigger still targets next trading day (Monday)
    ok_wk_fri, td_wk_fri, _ = check_slot_schedule_gate(
        "weekend", cal, now_dt=datetime(2026, 12, 25, 20, 0, tzinfo=BEIJING_TZ)
    )
    assert ok_wk_fri is True
    assert td_wk_fri == "2026-12-28"

    # Auto-slot routing across trading day, weekend, and weekday holiday (aligned with forbid_before_bj/wait windows)
    assert resolve_auto_slot(datetime(2026, 12, 28, 8, 25, tzinfo=BEIJING_TZ), cal) == "premarket"
    assert resolve_auto_slot(datetime(2026, 12, 28, 9, 15, tzinfo=BEIJING_TZ), cal) == "premarket"
    assert resolve_auto_slot(datetime(2026, 12, 28, 9, 16, tzinfo=BEIJING_TZ), cal) == "auction"
    assert resolve_auto_slot(datetime(2026, 12, 28, 9, 25, tzinfo=BEIJING_TZ), cal) == "auction"
    assert resolve_auto_slot(datetime(2026, 12, 28, 9, 55, tzinfo=BEIJING_TZ), cal) == "news_refresh_intraday"
    assert resolve_auto_slot(datetime(2026, 12, 28, 10, 15, tzinfo=BEIJING_TZ), cal) == "news_refresh_intraday"
    assert resolve_auto_slot(datetime(2026, 12, 28, 11, 25, tzinfo=BEIJING_TZ), cal) == "news_refresh_intraday"
    assert resolve_auto_slot(datetime(2026, 12, 28, 11, 30, tzinfo=BEIJING_TZ), cal) == "news_refresh_intraday"
    assert resolve_auto_slot(datetime(2026, 12, 28, 11, 31, tzinfo=BEIJING_TZ), cal) == "midday"
    assert resolve_auto_slot(datetime(2026, 12, 28, 11, 35, tzinfo=BEIJING_TZ), cal) == "midday"
    assert resolve_auto_slot(datetime(2026, 12, 28, 12, 55, tzinfo=BEIJING_TZ), cal) == "midday"
    assert resolve_auto_slot(datetime(2026, 12, 28, 13, 30, tzinfo=BEIJING_TZ), cal) == "news_refresh_intraday"
    assert resolve_auto_slot(datetime(2026, 12, 28, 14, 18, tzinfo=BEIJING_TZ), cal) == "news_refresh_intraday"
    assert resolve_auto_slot(datetime(2026, 12, 28, 14, 19, tzinfo=BEIJING_TZ), cal) == "close_decision"
    assert resolve_auto_slot(datetime(2026, 12, 28, 14, 25, tzinfo=BEIJING_TZ), cal) == "close_decision"
    assert resolve_auto_slot(datetime(2026, 12, 28, 14, 55, tzinfo=BEIJING_TZ), cal) == "close_decision"
    assert resolve_auto_slot(datetime(2026, 12, 28, 20, 30, tzinfo=BEIJING_TZ), cal) == "afterhours"
    assert resolve_auto_slot(datetime(2026, 12, 27, 20, 0, tzinfo=BEIJING_TZ), cal) == "weekend"
    assert resolve_auto_slot(datetime(2026, 12, 27, 9, 0, tzinfo=BEIJING_TZ), cal) == "news_refresh"
    assert resolve_auto_slot(datetime(2026, 12, 27, 21, 0, tzinfo=BEIJING_TZ), cal) == "news_refresh"
    assert resolve_auto_slot(datetime(2026, 12, 26, 20, 0, tzinfo=BEIJING_TZ), cal) == "news_refresh"
    assert resolve_auto_slot(datetime(2027, 1, 1, 14, 25, tzinfo=BEIJING_TZ), cal) == "news_refresh"

    # Freshness guard
    assert_fresh_trade_date("2027-01-04", "2027-01-04", "test")
    assert_fresh_trade_date("2026-12-31", "2027-01-04", "premarket", allow_previous_trading_day=True, cal=cal)
    with pytest.raises(ValueError, match=STALE_DATA):
        assert_fresh_trade_date("2026-12-30", "2027-01-04", "test")


def test_http_client_no_4xx_retry_closes_session_and_redacts_secrets(monkeypatch) -> None:
    monkeypatch.setenv("MAIL_CODE", "SECRET_CODE_888")

    # 404 must fail immediately without retry, and newly created Session must close
    resp_404 = MagicMock(status_code=404, url="https://example.com/api?k=SECRET_CODE_888")
    mock_sess = MagicMock()
    mock_sess.__enter__.return_value = mock_sess
    mock_sess.request.return_value = resp_404

    with patch("ashare.sources.http_client.create_session", return_value=mock_sess):
        with pytest.raises(HttpFetchError) as exc_info:
            fetch_text(
                "https://example.com/api?k=SECRET_CODE_888",
                retries=3,
                min_interval_sec=0.0,
                jitter_max_sec=0.0,
            )
    assert mock_sess.request.call_count == 1
    assert mock_sess.__exit__.call_count == 1
    assert exc_info.value.status_code == 404
    assert "SECRET_CODE_888" not in str(exc_info.value)
    assert REDACTED in str(exc_info.value)

    # 500 should retry and succeed on second attempt
    resp_500 = MagicMock(status_code=500, url="https://example.com/ok")
    resp_200 = MagicMock(status_code=200, url="https://example.com/ok", text="ok", encoding="utf-8")
    mock_sess_retry = MagicMock()
    mock_sess_retry.__enter__.return_value = mock_sess_retry
    mock_sess_retry.request.side_effect = [resp_500, resp_200]

    with (
        patch("ashare.sources.http_client.create_session", return_value=mock_sess_retry),
        patch("ashare.sources.http_client.time.sleep"),
    ):
        res = fetch_text(
            "https://example.com/ok",
            retries=2,
            min_interval_sec=0.0,
            jitter_max_sec=0.0,
        )
    assert res.text == "ok"
    assert mock_sess_retry.request.call_count == 2
    assert mock_sess_retry.__exit__.call_count == 1


def test_etf_dual_source_fallback_and_freshness() -> None:
    tx_line = (
        'v_sh588170="1~科创半导体ETF~588170~1.250~1.200~1.210~100000~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~'
        '20261225150000~0.050~4.17~1.260~1.205~0~0~12500~2.5";'
    )
    sina_line = (
        'var hq_str_sh588170="科创半导体ETF,1.210,1.200,1.250,1.260,1.205,1.249,1.250,10000000,125000000,'
        '0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,2026-12-25,15:00:00,00";'
    )

    with patch(
        "ashare.sources.etf.fetch_text",
        return_value=HttpResult("https://qt.gtimg.cn/q=...", 200, tx_line, 20),
    ):
        panel = fetch_star_etf_panel(expected_trade_date="2026-12-25")
    assert panel["ok"] is True
    assert panel["source"] == "tencent"
    assert panel["data_time"] == "2026-12-25 15:00:00"
    assert panel["items"][0]["code"] == "588170"
    assert panel["items"][0]["pct_chg"] == 4.17

    # Stale primary triggers fallback to fresh Sina backup
    tx_stale = tx_line.replace("20261225150000", "20261224150000")
    with patch(
        "ashare.sources.etf.fetch_text",
        side_effect=[
            HttpResult("https://qt.gtimg.cn/q=...", 200, tx_stale, 20),
            HttpResult("https://hq.sinajs.cn/list=...", 200, sina_line, 25),
        ],
    ):
        panel_fb = fetch_star_etf_panel(expected_trade_date="2026-12-25")
    assert panel_fb["ok"] is True
    assert panel_fb["source"] == "sina"
    assert panel_fb["data_time"] == "2026-12-25 15:00:00"
    assert panel_fb["items"][0]["code"] == "588170"
