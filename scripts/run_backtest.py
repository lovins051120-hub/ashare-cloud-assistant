#!/usr/bin/env python3
"""Local offline Phase 4 backtest & risk-mechanics stress test CLI (never modifies settings.json)."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ashare.backtest.engine import (  # noqa: E402
    DEFAULT_CACHE_DIR,
    BaostockDataLoader,
    format_backtest_report,
    run_backtest_simulation,
)
from ashare.calendar import TradingCalendar  # noqa: E402
from ashare.config import (  # noqa: E402
    AccountConfigError,
    load_account_config,
    load_settings,
    now_beijing,
    resolve_initial_capital,
)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="本机离线历史回测与交易机制压测（依赖 baostock，绝不自动改写 settings.json）")
    parser.add_argument("--start", default="", help="回测起始日期 YYYY-MM-DD（默认近1年滚动）")
    parser.add_argument("--end", default="", help="回测结束日期 YYYY-MM-DD（默认最近交易日）")
    parser.add_argument("--capital", type=float, default=None, help="自定义初始本金（元）")
    parser.add_argument(
        "--benchmark",
        default="",
        choices=("", "000001", "000300", "399001", "399006", "000688"),
        help="对比基准代码（默认读 settings.json）",
    )
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    parser.add_argument("--max-stocks", type=int, default=None, help="调试用：限制拉取股票数上限")
    parser.add_argument("--write-report", action="store_true", help="输出 Markdown 报告到 reports/backtest_calibration.md")
    parser.add_argument("--report-path", type=Path, default=REPO_ROOT / "reports" / "backtest_calibration.md")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    cal = TradingCalendar.load()
    settings = load_settings()
    account_cfg = load_account_config()

    try:
        capital = resolve_initial_capital(account_cfg, cli_capital=args.capital)
    except AccountConfigError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    end_date = args.end.strip() or cal.latest_trading_day_on_or_before(now_beijing().date())
    if args.start.strip():
        start_date = args.start.strip()
    else:
        from datetime import date

        start_date = (date.fromisoformat(end_date) - timedelta(days=365)).isoformat()

    bench = args.benchmark.strip() or str((settings.get("benchmark") or {}).get("default") or "000001")

    loader = BaostockDataLoader(cache_dir=args.cache_dir)
    dataset = loader.load_dataset(
        start_date=start_date,
        end_date=end_date,
        cal=cal,
        max_stocks=args.max_stocks,
    )

    res_close = run_backtest_simulation(
        dataset,
        start_date=start_date,
        end_date=end_date,
        initial_capital=capital,
        benchmark_code=bench,
        entry_mode="close_t",
        account_cfg=account_cfg,
        settings_cfg=settings,
        cal=cal,
    )
    res_t1 = run_backtest_simulation(
        dataset,
        start_date=start_date,
        end_date=end_date,
        initial_capital=capital,
        benchmark_code=bench,
        entry_mode="open_t1",
        account_cfg=account_cfg,
        settings_cfg=settings,
        cal=cal,
    )

    report_md = format_backtest_report(res_close, t1_open_res=res_t1)
    if args.write_report:
        args.report_path.parent.mkdir(parents=True, exist_ok=True)
        args.report_path.write_text(report_md, encoding="utf-8")
        print(f"报告已写入: {args.report_path}")

    summary = {
        "close_t": {k: v for k, v in res_close.items() if k not in ("daily_signals", "trades", "nav_curve")},
        "open_t1": {k: v for k, v in res_t1.items() if k not in ("daily_signals", "trades", "nav_curve")},
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
