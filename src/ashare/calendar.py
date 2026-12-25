"""China A-share trading calendar and strict trade-date freshness validation."""

from __future__ import annotations

import json
from bisect import bisect_left, bisect_right
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable

from ashare.config import DATA_DIR, now_beijing

DEFAULT_CALENDAR_PATH = DATA_DIR / "calendar.json"


class TradingCalendar:
    """Deterministic A-share trading day lookup backed by data/calendar.json."""

    def __init__(self, trading_days: Iterable[str]) -> None:
        cleaned = sorted({str(d).strip()[:10] for d in trading_days if len(str(d).strip()) >= 10})
        if not cleaned:
            raise ValueError("交易日历为空。")
        self._days: list[str] = cleaned
        self._day_set: set[str] = set(cleaned)

    @classmethod
    def load(cls, path: Path = DEFAULT_CALENDAR_PATH) -> "TradingCalendar":
        if not path.exists():
            raise FileNotFoundError(f"缺少交易日历文件: {path}")
        payload = json.loads(path.read_text(encoding="utf-8"))
        days = payload.get("trading_days") if isinstance(payload, dict) else payload
        return cls(days or [])

    @staticmethod
    def _norm(dt: date | datetime | str) -> str:
        if isinstance(dt, datetime):
            return dt.strftime("%Y-%m-%d")
        if isinstance(dt, date):
            return dt.strftime("%Y-%m-%d")
        s = str(dt).strip()
        if len(s) == 8 and s.isdigit():
            return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
        return s[:10]

    @property
    def min_day(self) -> str:
        return self._days[0]

    @property
    def max_day(self) -> str:
        return self._days[-1]

    def is_trading_day(self, dt: date | datetime | str) -> bool:
        d = self._norm(dt)
        if d <= self.max_day and d >= self.min_day:
            return d in self._day_set
        # Beyond calendar coverage: conservative weekday fallback only for far future
        parsed = datetime.strptime(d, "%Y-%m-%d").date()
        return parsed.weekday() < 5

    def prev_trading_day(self, dt: date | datetime | str) -> str:
        d = self._norm(dt)
        idx = bisect_left(self._days, d) - 1
        if idx < 0:
            raise ValueError(f"交易日历中没有早于 {d} 的交易日。")
        return self._days[idx]

    def next_trading_day(self, dt: date | datetime | str) -> str:
        d = self._norm(dt)
        idx = bisect_right(self._days, d)
        if idx >= len(self._days):
            cur = datetime.strptime(d, "%Y-%m-%d").date() + timedelta(days=1)
            while cur.weekday() >= 5:
                cur += timedelta(days=1)
            return cur.strftime("%Y-%m-%d")
        return self._days[idx]

    def latest_trading_day_on_or_before(self, dt: date | datetime | str) -> str:
        d = self._norm(dt)
        if d in self._day_set:
            return d
        return self.prev_trading_day(d)

    def trading_days_between(self, start_dt: date | datetime | str, end_dt: date | datetime | str) -> int:
        """Return number of trading days in [start_dt, end_dt]."""
        s = self._norm(start_dt)
        e = self._norm(end_dt)
        if e < s:
            return 0
        left = bisect_left(self._days, s)
        right = bisect_right(self._days, e)
        return max(0, right - left)

    def listed_trading_days(self, list_date: str | None, as_of: date | datetime | str) -> int | None:
        """Count trading days since listing date up to as_of (returns None if unknown)."""
        if not list_date:
            return None
        s = self._norm(list_date)
        if len(s) != 10 or s.startswith("0000") or s == "-":
            return None
        e = self._norm(as_of)
        if s < self.min_day:
            # Listed well before calendar start (>= several hundred trading days)
            return 999
        return self.trading_days_between(s, e)


def check_slot_schedule_gate(slot: str, cal: TradingCalendar, now_dt: datetime | None = None) -> tuple[bool, str, str]:
    """Return (should_run, target_trade_date, reason).

    - Weekday trading slots silently skip on holidays/weekends.
    - Weekend slot runs on Sunday (or manual invocation) and targets next trading day.
    """
    dt = now_dt or now_beijing()
    today_str = dt.strftime("%Y-%m-%d")
    if slot == "weekend":
        target = cal.next_trading_day(today_str)
        return True, target, f"周末要闻汇总，面向下一交易日 {target}"

    if not cal.is_trading_day(today_str):
        return False, "", f"{today_str} 非 A 股交易日，静默退出"
    return True, today_str, f"{today_str} 为交易日，正常执行"


def assert_fresh_trade_date(
    actual_date: str,
    expected_date: str,
    source_name: str,
    *,
    allow_previous_trading_day: bool = False,
    cal: TradingCalendar | None = None,
) -> None:
    """Strictly verify returned data date matches expected trade date (never accept stale data)."""
    norm_actual = TradingCalendar._norm(actual_date) if actual_date else ""
    norm_expected = TradingCalendar._norm(expected_date)
    if norm_actual == norm_expected:
        return
    if allow_previous_trading_day and cal is not None:
        prev_day = cal.prev_trading_day(norm_expected)
        if norm_actual == prev_day:
            return
    raise ValueError(
        f"数据源[{source_name}]返回日期过期或异常：期望 {norm_expected}，实际返回 {norm_actual or '空'}"
    )
