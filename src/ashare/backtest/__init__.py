"""Local offline historical backtesting & risk-mechanics stress testing."""

from ashare.backtest.engine import (
    BENCHMARK_TO_BS_CODE,
    DEFAULT_CACHE_DIR,
    BacktestDataset,
    BaostockDataLoader,
    compute_proxy_sentiment,
    compute_proxy_stock_score,
    convert_hfq_ma_to_raw,
    format_backtest_report,
    run_backtest_simulation,
)

__all__ = [
    "BENCHMARK_TO_BS_CODE",
    "DEFAULT_CACHE_DIR",
    "BacktestDataset",
    "BaostockDataLoader",
    "compute_proxy_sentiment",
    "compute_proxy_stock_score",
    "convert_hfq_ma_to_raw",
    "format_backtest_report",
    "run_backtest_simulation",
]
