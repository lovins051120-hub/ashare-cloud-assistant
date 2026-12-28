"""China A-share trading calendar and strict trade-date freshness validation."""

from __future__ import annotations

import json
from bisect import bisect_left, bisect_right
from datetime import date, datetime
from pathlib import Path
from typing import Iterable

from ashare.config import DATA_DIR, now_beijing

DEFAULT_CALENDAR_PATH = DATA_DIR / "calendar.json"

SKIP_NON_TRADING_DAY = "SKIP_NON_TRADING_DAY"
STALE_DATA = "STALE_DATA"
VALID_SLOTS: frozenset[str] = frozenset(
    {"premarket", "auction", "midday", "close_decision", "afterhours", "weekend"}
)


class CalendarExpiredError(RuntimeError):
    """Raised when a lookup exceeds the coverage end date of data/calendar.json."""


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
        if len(s) >= 10:
            candidate = s[:10]
            datetime.strptime(candidate, "%Y-%m-%d")
            return candidate
        raise ValueError(f"无效日期格式: {dt!r}")

    @property
    def min_day(self) -> str:
        return self._days[0]

    @property
    def max_day(self) -> str:
        return self._days[-1]

    def _assert_not_after_max(self, d: str, *, strict_ge: bool = False) -> None:
        expired = d >= self.max_day if strict_ge else d > self.max_day
        if expired:
            raise CalendarExpiredError(
                f"交易日历仅覆盖至 {self.max_day}，无法安全判定 {d}；请先更新 data/calendar.json。"
            )

    def _assert_not_before_min(self, d: str) -> None:
        if d < self.min_day:
            raise ValueError(f"日期 {d} 早于交易日历起点 {self.min_day}。")

    def days_until_expiry(self, as_of: date | datetime | str | None = None) -> int:
        """Return natural days remaining until max_day (negative if already expired)."""
        ref_str = self._norm(as_of if as_of is not None else now_beijing())
        max_dt = date.fromisoformat(self.max_day)
        ref_dt = date.fromisoformat(ref_str)
        return (max_dt - ref_dt).days

    def needs_renewal_warning(
        self,
        as_of: date | datetime | str | None = None,
        *,
        threshold_days: int = 30,
    ) -> bool:
        """Return True when remaining calendar coverage is strictly below threshold_days."""
        return self.days_until_expiry(as_of) < threshold_days

    def is_trading_day(self, dt: date | datetime | str) -> bool:
        d = self._norm(dt)
        self._assert_not_after_max(d)
        self._assert_not_before_min(d)
        return d in self._day_set

    def prev_trading_day(self, dt: date | datetime | str) -> str:
        d = self._norm(dt)
        self._assert_not_after_max(d)
        self._assert_not_before_min(d)
        idx = bisect_left(self._days, d) - 1
        if idx < 0:
            raise ValueError(f"交易日历中没有早于 {d} 的交易日。")
        return self._days[idx]

    def next_trading_day(self, dt: date | datetime | str) -> str:
        d = self._norm(dt)
        # On max_day itself there is no subsequent trading day in the calendar.
        self._assert_not_after_max(d, strict_ge=True)
        self._assert_not_before_min(d)
        idx = bisect_right(self._days, d)
        return self._days[idx]

    def latest_trading_day_on_or_before(self, dt: date | datetime | str) -> str:
        d = self._norm(dt)
        self._assert_not_after_max(d)
        self._assert_not_before_min(d)
        if d in self._day_set:
            return d
        return self.prev_trading_day(d)

    def trading_days_between(
        self,
        start_dt: date | datetime | str,
        end_dt: date | datetime | str,
    ) -> int:
        """Return number of trading days in [start_dt, end_dt]."""
        s = self._norm(start_dt)
        e = self._norm(end_dt)
        self._assert_not_after_max(s)
        self._assert_not_after_max(e)
        self._assert_not_before_min(s)
        self._assert_not_before_min(e)
        if e < s:
            return 0
        left = bisect_left(self._days, s)
        right = bisect_right(self._days, e)
        return max(0, right - left)

    def listed_trading_days(
        self,
        list_date: str | None,
        as_of: date | datetime | str,
    ) -> int | None:
        """Count trading days since listing date up to as_of (returns None if unknown)."""
        if not list_date:
            return None
        raw = str(list_date).strip()
        if not raw or raw.startswith("0000") or raw == "-":
            return None
        try:
            s = self._norm(raw)
        except ValueError:
            return None
        e = self._norm(as_of)
        self._assert_not_after_max(e)
        if e < s:
            return 0
        if s < self.min_day:
            # Listed well before calendar start (>= several hundred trading days)
            return 999
        return self.trading_days_between(s, e)


def check_slot_schedule_gate(
    slot: str,
    cal: TradingCalendar,
    now_dt: datetime | None = None,
) -> tuple[bool, str, str]:
    """Return (should_run, target_trade_date, reason).

    - Validates slot against VALID_SLOTS.
    - Weekday trading slots silently skip on holidays/weekends.
    - Weekend slot runs on Sunday (or manual invocation) and targets next trading day;
      if a delayed Sunday job crosses midnight into a trading morning before 09:15 BJ,
      it still targets that same trading day instead of jumping to the day after.
    """
    if slot not in VALID_SLOTS:
        raise ValueError(f"非法槽位 '{slot}'，允许值为: {sorted(VALID_SLOTS)}")

    dt = now_dt or now_beijing()
    today_str = dt.strftime("%Y-%m-%d")
    if slot == "weekend":
        if cal.is_trading_day(today_str) and dt.strftime("%H:%M:%S") < "09:15:00":
            target = today_str
        else:
            target = cal.next_trading_day(today_str)
        return True, target, f"周末要闻汇总，面向下一交易日 {target}"

    if not cal.is_trading_day(today_str):
        return False, "", f"{SKIP_NON_TRADING_DAY}: {today_str} 非 A 股交易日，静默退出"
    return True, today_str, f"{today_str} 为交易日，正常执行"


def resolve_auto_slot(
    now_dt: datetime | None,
    cal: TradingCalendar,
) -> str:
    """Deterministically map a Beijing timestamp to the right schedule slot."""
    dt = now_dt or now_beijing()
    today_str = dt.strftime("%Y-%m-%d")
    hhmm = dt.strftime("%H:%M")

    if not cal.is_trading_day(today_str):
        if dt.weekday() == 6 and "19:30" <= hhmm < "20:45":
            return "weekend"
        return "news_refresh"

    if hhmm < "09:16":
        return "premarket"
    if hhmm < "09:40":
        return "auction"
    if hhmm < "11:31":
        return "news_refresh_intraday"
    if hhmm < "13:05":
        return "midday"
    if hhmm < "14:19":
        return "news_refresh_intraday"
    if hhmm < "15:05":
        return "close_decision"
    return "afterhours"


def assert_fresh_trade_date(
    actual_date: str,
    expected_date: str,
    source_name: str,
    *,
    allow_previous_trading_day: bool = False,
    cal: TradingCalendar | None = None,
) -> None:
    """Strictly verify returned data date matches expected trade date (never accept stale data)."""
    norm_actual = ""
    if actual_date:
        try:
            norm_actual = TradingCalendar._norm(actual_date)
        except ValueError:
            norm_actual = str(actual_date).strip()
    norm_expected = TradingCalendar._norm(expected_date)
    if norm_actual == norm_expected:
        return
    if allow_previous_trading_day and cal is not None:
        prev_day = cal.prev_trading_day(norm_expected)
        if norm_actual == prev_day:
            return
    raise ValueError(
        f"{STALE_DATA}: 数据源[{source_name}]返回日期过期或异常：期望 {norm_expected}，实际返回 {norm_actual or '空'}"
    )
