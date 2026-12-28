#!/usr/bin/env python3
"""Unified snapshot replay & honest data coverage manifest generator CLI."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ashare.config import DATA_DIR, SITE_DATA_DIR, load_account_config, load_settings  # noqa: E402
from ashare.engine.replay import (  # noqa: E402
    build_coverage_manifest,
    load_replay_archive,
    replay_continuous_strategy,
    replay_exact_snapshots,
    write_coverage_manifest,
)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="统一快照重放与真实数据覆面清单生成器")
    parser.add_argument("--mode", choices=("exact", "continuous", "manifest"), default="manifest", help="运行模式")
    parser.add_argument("--pricing", choices=("daily", "minute"), default="daily", help="continuous 模式定价粒度")
    parser.add_argument("--slot", choices=("midday", "close_decision"), default="close_decision", help="exact 模式槽位")
    parser.add_argument("--start", default="", help="起始日期 YYYY-MM-DD")
    parser.add_argument("--end", default="", help="结束日期 YYYY-MM-DD")
    parser.add_argument("--capital", type=float, default=20000.0, help="continuous 模式初始资金")
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR, help="快照数据目录")
    parser.add_argument("--site-data-dir", type=Path, default=SITE_DATA_DIR, help="站点静态数据目录")
    parser.add_argument(
        "--out-manifest",
        type=Path,
        default=DATA_DIR / "reports" / "coverage_manifest.json",
        help="覆面清单输出路径",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    archive = load_replay_archive(data_dir=args.data_dir, site_data_dir=args.site_data_dir)
    all_dates = sorted(set(archive["snapshots"].keys()) | set(archive["eod_history"].keys()))
    dates = [
        d
        for d in all_dates
        if (not args.start or d >= args.start) and (not args.end or d <= args.end)
    ]

    daily_by_date: dict[str, dict[str, Any]] = {}
    market_by_date: dict[str, dict[str, Any]] = {}
    for td in dates:
        hist = archive["eod_history"].get(td) or {}
        eod = hist.get("eod_settlement") or {}
        if isinstance(eod.get("quotes_by_code"), dict):
            daily_by_date[td] = dict(eod["quotes_by_code"])
        snap_cls = (archive["snapshots"].get(td) or {}).get("close_decision") or {}
        market_by_date[td] = {
            "sentiment": snap_cls.get("sentiment") or hist.get("sentiment") or {"applicable": True, "score": 50.0},
            "market_regime": snap_cls.get("market_regime") or eod.get("market_regime") or {"regime": "attack", "regime_code": 2},
            "benchmark_closes": eod.get("benchmark_closes") or {"000001": 3500.0},
            "benchmark_prev_closes": eod.get("benchmark_prev_closes") or eod.get("benchmark_closes") or {"000001": 3500.0},
            "zt_codes": list(eod.get("zt_codes") or []),
        }

    manifest = build_coverage_manifest(
        daily_bars_by_date_code=daily_by_date,
        minute_bars_by_date_code=archive["minute_archives"],
    )
    write_coverage_manifest(args.out_manifest, manifest)

    if args.mode == "manifest":
        print(
            json.dumps(
                {
                    "ok": True,
                    "mode": "manifest",
                    "out_manifest": str(args.out_manifest),
                    "daily_scope": manifest["daily_scope"],
                    "minute_scope": {
                        "label": manifest["minute_scope"]["label"],
                        "dates_count": len(manifest["minute_scope"]["dates"]),
                        "complete_pairs_count": manifest["minute_scope"]["complete_pairs_count"],
                    },
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    cfg = load_account_config()
    settings = load_settings()
    if args.mode == "exact":
        res = replay_exact_snapshots(
            snapshots_dir=args.data_dir / "snapshots",
            dates=dates,
            slot=args.slot,
            account_cfg=cfg,
            settings_cfg=settings,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    def _snap_selector(td: str, _ctx: dict[str, Any]) -> list[dict[str, Any]]:
        snap_cls = (archive["snapshots"].get(td) or {}).get("close_decision") or {}
        return list(snap_cls.get("candidates") or [])

    res = replay_continuous_strategy(
        dates=dates,
        candidate_selector=_snap_selector,
        daily_bars_by_date_code=daily_by_date,
        minute_bars_by_date_code=archive["minute_archives"],
        market_by_date=market_by_date,
        pricing_mode=args.pricing,
        initial_capital=args.capital,
        account_cfg=cfg,
        settings_cfg=settings,
    )
    print(
        json.dumps(
            {
                "ok": res["status"] == "COMPLETED",
                "status": res["status"],
                "pricing_mode": res["pricing_mode"],
                "last_trusted_date": res["last_trusted_date"],
                "missing_coverage": res["missing_coverage"],
                "trades_count": len(res["trades"]),
                "nav_days": len(res["nav_history"]),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if res["status"] == "COMPLETED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
