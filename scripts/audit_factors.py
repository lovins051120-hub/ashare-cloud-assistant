#!/usr/bin/env python3
"""Offline factor audit CLI: runs 4-cell synthetic + real attribution, timestamp-purged walk-forward & 4-arm ablation.

Strictly keeps online `config/settings.json` scoring weights FROZEN and writes `data/reports/factor_audit_latest.{md,json}`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ashare.backtest.factor_audit import (
    _build_scored_cache,
    format_factor_audit_markdown,
    run_four_arm_ablation_and_baselines,
    run_four_cell_attribution,
    run_purged_walkforward_audit,
    verify_four_cell_synthetic_golden_tables,
    verify_future_label_tamper_invariance,
)
from ashare.backtest.pack import load_monthly_shards
from ashare.config import load_account_config, load_settings
from ashare.engine.versioning import compute_strategy_rule_version


def _load_research_dataset(research_root: Path, expected_build_id: str = "") -> dict:
    latest_path = research_root / "latest.json"
    if not latest_path.exists():
        raise FileNotFoundError(f"未找到本地评分前研究库索引: {latest_path}（请先运行 build_backtest_pack.py --research-dir）")
    latest = json.loads(latest_path.read_text(encoding="utf-8"))
    bid = str(latest.get("build_id") or "")
    if expected_build_id and bid != expected_build_id:
        raise ValueError(f"研究库 build_id({bid}) 与线上回测包 build_id({expected_build_id}) 不一致，请重新全量重建！")
    ver_dir = research_root / str(latest.get("path") or f"v/{bid}")
    meta = json.loads((ver_dir / "meta.json").read_text(encoding="utf-8"))
    pre_filter = json.loads((ver_dir / "pre_filter_by_day.json").read_text(encoding="utf-8"))
    fwd_bars = json.loads((ver_dir / "forward_bars.json").read_text(encoding="utf-8"))
    fwd_divs = json.loads((ver_dir / "forward_divs.json").read_text(encoding="utf-8"))
    return {
        "build_id": bid,
        "days": list(meta.get("days") or []),
        "meta": meta,
        "pre_filter_by_day": pre_filter,
        "forward_bars": fwd_bars,
        "forward_divs": fwd_divs,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run offline 4-cell attribution, timestamp-purged walk-forward & 4-arm factor audit")
    parser.add_argument("--pack-dir", default="site/data/backtest", help="Published versioned backtest shards directory")
    parser.add_argument("--research-dir", default="data/backtest_research", help="Local pre-filter research dataset directory")
    parser.add_argument("--out-md", default="data/reports/factor_audit_latest.md", help="Output Markdown report path")
    parser.add_argument("--out-json", default="data/reports/factor_audit_latest.json", help="Output structured JSON path")
    parser.add_argument("--capital", type=float, default=20000.0, help="Capital for real 13-month 4-cell attribution")
    parser.add_argument("--horizon", type=int, default=5, help="Forward holding horizon in trading days")
    parser.add_argument("--seeds", type=int, default=100, help="Random baseline seeds")
    parser.add_argument("--top-k", type=int, default=5, help="Daily top-K picks for ablation/baselines")
    args = parser.parse_args(argv)

    settings = load_settings()
    account_cfg = load_account_config()
    rule_ver_info = compute_strategy_rule_version(settings, account_cfg)
    rule_ver = str(rule_ver_info["strategy_rule_version"])

    # 1. Mandatory 4-cell synthetic golden tables + mutation-safe self-check
    syn = verify_four_cell_synthetic_golden_tables()
    if not syn["ok"]:
        raise RuntimeError(f"四格合成真值验收失败: {syn['errors']}")

    # 2. Load versioned backtest pack & matching local research dataset
    idx, pack = load_monthly_shards(REPO_ROOT / args.pack_dir)
    build_id = str(idx.get("build_id") or "")
    research = _load_research_dataset(REPO_ROOT / args.research_dir, expected_build_id=build_id)

    # 3. Real 13-month 4-cell attribution
    four_cell_real = run_four_cell_attribution(
        pack,
        initial_capital=float(args.capital),
        account_cfg=account_cfg,
        settings_cfg=settings,
        drawdown_mode="cooldown",
    )

    # 4. Pre-score once, run tamper invariance, purged walk-forward + frozen holdout, and 4-arm ablation + 100-seed baselines
    scored_cache = _build_scored_cache(research)
    fit_idx = max(args.horizon + 20, len(research["days"]) // 2)
    tamper = verify_future_label_tamper_invariance(research, fit_idx=fit_idx, horizon=args.horizon, top_k=args.top_k)
    if not tamper["invariant"]:
        raise RuntimeError(f"未来标签篡改不变性校验失败: {tamper}")

    wf = run_purged_walkforward_audit(
        research,
        horizon=args.horizon,
        holdout_ratio=0.25,
        top_k=args.top_k,
        account_cfg=account_cfg,
        _scored_cache=scored_cache,
    )
    ablation = run_four_arm_ablation_and_baselines(
        research,
        horizon=args.horizon,
        top_k=args.top_k,
        seeds=args.seeds,
        account_cfg=account_cfg,
        _scored_cache=scored_cache,
    )

    md = format_factor_audit_markdown(
        build_id=build_id,
        strategy_rule_version=rule_ver,
        four_cell_synthetic=syn,
        four_cell_real=four_cell_real,
        walkforward=wf,
        ablation=ablation,
        tamper_check=tamper,
        extra_params={"实盘包四格检验本金": f"{args.capital:.0f} 元"},
    )

    out_md = REPO_ROOT / args.out_md
    out_json = REPO_ROOT / args.out_json
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text(md, encoding="utf-8")

    summary_payload = {
        "ok": True,
        "online_weights_frozen": True,
        "build_id": build_id,
        "strategy_rule_version": rule_ver,
        "four_cell_synthetic": syn,
        "four_cell_real": four_cell_real,
        "tamper_check": tamper,
        "walkforward": wf,
        "ablation": ablation,
    }
    out_json.write_text(json.dumps(summary_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "ok": True,
                "build_id": build_id,
                "out_md": str(out_md),
                "out_json": str(out_json),
                "synthetic_ok": syn["ok"],
                "tamper_invariant": tamper["invariant"],
                "selected_arm_on_dev": wf["selected_arm_on_dev"],
                "real_four_cell_return_pct": {k: four_cell_real["cells"][k]["total_return_pct"] for k in ("A", "B", "C", "D")},
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
