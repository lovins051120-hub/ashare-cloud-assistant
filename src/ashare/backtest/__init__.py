"""Offline & pure-HTTP historical backtesting, monthly sharding, and risk-mechanics stress testing."""

from ashare.backtest.engine import (
    BENCHMARK_CODES,
    BENCHMARK_TO_BS_CODE,
    DEFAULT_CACHE_DIR,
    BacktestDataset,
    BaostockDataLoader,
    build_effective_account_cfg,
    compute_corporate_action_adjustment,
    compute_proxy_sentiment,
    compute_proxy_stock_score,
    convert_hfq_ma_to_raw,
    extract_backtest_pack,
    format_backtest_report,
    run_backtest_simulation,
    run_pack_backtest_simulation,
)
from ashare.backtest.http_loader import (
    BENCHMARK_TO_TX_CODE,
    HttpBacktestDataLoader,
    parse_tencent_dividend_dict,
    reconstruct_raw_bars_and_dividends,
)
from ashare.backtest.pack import (
    load_monthly_shards,
    merge_monthly_shards,
    split_pack_into_monthly_shards,
    write_monthly_shards,
)

__all__ = [
    "BENCHMARK_CODES",
    "BENCHMARK_TO_BS_CODE",
    "BENCHMARK_TO_TX_CODE",
    "DEFAULT_CACHE_DIR",
    "BacktestDataset",
    "BaostockDataLoader",
    "HttpBacktestDataLoader",
    "build_effective_account_cfg",
    "compute_corporate_action_adjustment",
    "compute_proxy_sentiment",
    "compute_proxy_stock_score",
    "convert_hfq_ma_to_raw",
    "extract_backtest_pack",
    "format_backtest_report",
    "load_monthly_shards",
    "merge_monthly_shards",
    "parse_tencent_dividend_dict",
    "reconstruct_raw_bars_and_dividends",
    "run_backtest_simulation",
    "run_pack_backtest_simulation",
    "split_pack_into_monthly_shards",
    "write_monthly_shards",
]
