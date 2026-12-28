#!/usr/bin/env python3
"""Build or incrementally roll immutable monthly historical backtest shards under site/data/backtest/."""

from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ashare.backtest.engine import (  # noqa: E402
    DEFAULT_CACHE_DIR,
    BaostockDataLoader,
    extract_backtest_pack,
    extract_research_dataset,
    run_pack_backtest_simulation,
)
from ashare.backtest.http_loader import HttpBacktestDataLoader  # noqa: E402
from ashare.backtest.pack import (  # noqa: E402
    CASConflictError,
    load_monthly_shards,
    merge_monthly_shards,
    split_pack_into_monthly_shards,
    write_monthly_shards,
)
from ashare.backtest.risk_status import validate_dataset_coverage_and_integrity  # noqa: E402
from ashare.calendar import TradingCalendar  # noqa: E402
from ashare.config import SITE_DATA_DIR, load_account_config, load_settings, now_beijing  # noqa: E402
from ashare.engine.reporting import assert_no_ai_cliches  # noqa: E402
from ashare.engine.versioning import compute_strategy_rule_version  # noqa: E402
from ashare.git_ops import git_commit_and_push  # noqa: E402

DEFAULT_OUT_DIR = SITE_DATA_DIR / "backtest"
SANITY_CAPITALS = (5000.0, 20000.0, 100000.0)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="构建或周度增量滚动手机端不可变按月分片历史回测数据包")
    parser.add_argument("--start", default="", help="起始日期 YYYY-MM-DD（默认滚动近1年）")
    parser.add_argument("--end", default="", help="结束日期 YYYY-MM-DD（默认最近交易日）")
    parser.add_argument("--date", default="", help="--end 的别名，兼容工作流输入（不可绕过质量门禁）")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR, help="分片输出目录")
    parser.add_argument("--research-dir", type=Path, default=None, help="可选：输出本地评分前研究库目录（如 data/backtest_research）")
    parser.add_argument("--incremental", action="store_true", help="增量模式：仅重算自上次截止日起受影响月份")
    parser.add_argument("--full-rebuild", action="store_true", help="强制全量 13 个月原子重建（覆盖 --incremental）")
    parser.add_argument("--force-rebuild-end", action="store_true", help="即使目标日 <= 已发布截止日仍强制重算（修复异常末端日）")
    parser.add_argument("--expected-parent-build-id", default=None, help="CAS 期望父 build_id（默认读取构建开始时的 index.json）")
    parser.add_argument("--keep-months", type=int, default=13, help="滚动保留的最大自然月数（默认13）")
    parser.add_argument("--loader", choices=("http", "baostock"), default="http", help="数据源加载器（默认纯HTTP）")
    parser.add_argument("--workers", type=int, default=16, help="HTTP并发线程数")
    parser.add_argument("--max-qps", type=float, default=25.0, help="HTTP每秒最大请求数")
    parser.add_argument("--max-stocks", type=int, default=None, help="冒烟调试用：限制股票数")
    parser.add_argument("--skip-sohu-check", action="store_true", help="跳过搜狐交叉校验（仅离线冒烟调试用）")
    parser.add_argument("--skip-cninfo", action="store_true", help="跳过巨潮公告抓取（仅离线冒烟调试用）")
    parser.add_argument("--dry-run", action="store_true", help="演练模式：跑完全部拉数与门禁自检，不写盘不推送")
    parser.add_argument("--git-push", action="store_true", help="构建完成后提交并推送 site/data/backtest/")
    return parser.parse_args(argv)


def _compute_incremental_plan(
    out_dir: Path,
    *,
    target_end_date: str,
    cal: TradingCalendar,
    force_rebuild_end: bool = False,
) -> dict[str, Any]:
    """Determine incremental rebuild window & prior frozen carry_over without touching untouched months."""
    idx_path = out_dir / "index.json"
    if not idx_path.exists():
        default_start = (date.fromisoformat(target_end_date) - timedelta(days=365)).isoformat()
        return {"noop": False, "start_date": default_start, "end_date": target_end_date, "prior_carry_over": []}

    old_idx = json.loads(idx_path.read_text(encoding="utf-8"))
    old_end = str(old_idx.get("end_date") or "")
    if old_end and target_end_date <= old_end and not force_rebuild_end:
        return {"noop": True, "reason": f"无新交易日（目标 {target_end_date} <= 已发布 {old_end}，如需强制重算请传 --force-rebuild-end）"}

    anchor_end = min(old_end, target_end_date) if old_end else target_end_date
    old_ym = anchor_end[:7]
    ym_days = [d for d in cal._days if d.startswith(old_ym) and d <= target_end_date]
    start_d = ym_days[0] if ym_days else target_end_date

    prior_carry: list[Any] = []
    old_months = [m for m in (old_idx.get("months") or []) if str(m.get("ym", "")) < old_ym]
    if old_months:
        prev_file = out_dir / str(old_months[-1]["file"])
        if prev_file.exists():
            prev_shard = json.loads(prev_file.read_text(encoding="utf-8"))
            prior_carry = list(prev_shard.get("carry_over") or [])

    return {
        "noop": False,
        "start_date": start_d,
        "end_date": target_end_date,
        "prior_carry_over": prior_carry,
    }


def _verify_shards_parity(
    full_pack: dict[str, Any],
    index_obj: dict[str, Any],
    shards: dict[str, dict[str, Any]],
    *,
    account_cfg: dict[str, Any],
    settings: dict[str, Any],
) -> dict[str, Any]:
    """Self-check rebuilt shards against unsharded full_pack across capitals x 4-cell (entry_mode, exit_mode)."""
    merged = merge_monthly_shards(index_obj, shards)
    for cap in SANITY_CAPITALS:
        mode_pairs = (
            (("close_t", "close_t"), ("open_t1", "close_t"), ("close_t", "open_t1"), ("open_t1", "open_t1"))
            if cap == 20000.0
            else (("close_t", "close_t"), ("open_t1", "open_t1"))
        )
        for em, xm in mode_pairs:
            dmodes = ("cooldown", "lock", "off") if (cap == 20000.0 and em == xm) else ("cooldown",)
            for dmode in dmodes:
                r_unsharded = run_pack_backtest_simulation(
                    full_pack,
                    initial_capital=cap,
                    entry_mode=em,
                    exit_mode=xm,
                    drawdown_mode=dmode,
                    account_cfg=account_cfg,
                    settings_cfg=settings,
                )
                r_merged = run_pack_backtest_simulation(
                    merged,
                    initial_capital=cap,
                    entry_mode=em,
                    exit_mode=xm,
                    drawdown_mode=dmode,
                    account_cfg=account_cfg,
                    settings_cfg=settings,
                )
                if r_merged["summary"] != r_unsharded["summary"] or r_merged["trades"] != r_unsharded["trades"]:
                    raise RuntimeError(f"分片自检对拍不一致 (capital={cap}, entry={em}, exit={xm}, dmode={dmode})")

    assert_no_ai_cliches(json.dumps(index_obj, ensure_ascii=False))

    size_stats: dict[str, dict[str, int]] = {}
    total_raw = 0
    total_gz = 0
    for ym, sh in sorted(shards.items()):
        raw_b = (json.dumps(sh, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        gz_b = gzip.compress(raw_b, compresslevel=9)
        size_stats[ym] = {"raw_bytes": len(raw_b), "gzip_bytes": len(gz_b), "days": len(sh.get("days") or [])}
        total_raw += len(raw_b)
        total_gz += len(gz_b)
    return {"total_raw_bytes": total_raw, "total_gzip_bytes": total_gz, "shards": size_stats}


def _write_research_dataset(
    research_dir: Path,
    *,
    research_obj: dict[str, Any],
    coverage_report: dict[str, Any],
    strategy_rule_version: str,
) -> Path:
    build_id = str(research_obj["build_id"])
    ver_dir = research_dir / "v" / build_id
    ver_dir.mkdir(parents=True, exist_ok=True)

    def _atomic_dump(fp: Path, obj: Any) -> None:
        tmp = fp.with_name(f"{fp.name}.tmp")
        tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
        os.replace(tmp, fp)

    _atomic_dump(ver_dir / "pre_filter_by_day.json", research_obj["pre_filter_by_day"])
    _atomic_dump(ver_dir / "forward_bars.json", research_obj["forward_bars"])
    _atomic_dump(ver_dir / "forward_divs.json", research_obj["forward_divs"])

    meta = {
        "schema_version": 1,
        "build_id": build_id,
        "strategy_rule_version": strategy_rule_version,
        "start_date": research_obj["start_date"],
        "end_date": research_obj["end_date"],
        "days_count": len(research_obj["days"]),
        "days": research_obj["days"],
        "involved_stocks_count": len(research_obj["forward_bars"]),
        "coverage_ok": bool(coverage_report.get("ok", False)),
        "days_checked": int(coverage_report.get("days_checked", 0)),
    }
    _atomic_dump(ver_dir / "meta.json", meta)
    _atomic_dump(research_dir / "latest.json", {"build_id": build_id, "path": f"v/{build_id}", "updated_at_bj": now_beijing().strftime("%Y-%m-%d %H:%M:%S")})
    return ver_dir


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    cal = TradingCalendar.load()
    settings = load_settings()
    account_cfg = load_account_config()

    raw_end = (args.end or args.date).strip()
    now_bj_start = now_beijing()
    if raw_end:
        target_end = cal.latest_trading_day_on_or_before(date.fromisoformat(raw_end))
    else:
        # Avoid selecting today's date BEFORE 15:15 market close (prevents 02:28 unclosed pollution!)
        today_d = now_bj_start.date()
        if now_bj_start.strftime("%H:%M:%S") < "15:15:00" and cal.is_trading_day(today_d.isoformat()):
            target_end = cal.latest_trading_day_on_or_before(today_d - timedelta(days=1))
        else:
            target_end = cal.latest_trading_day_on_or_before(today_d)

    if not target_end:
        print(json.dumps({"ok": False, "error": "无法解析目标交易日"}, ensure_ascii=False), file=sys.stderr)
        return 2

    # Capture parent build_id at build start for optimistic CAS verification at publish time
    idx_path = args.out_dir / "index.json"
    observed_parent_id = ""
    if idx_path.exists():
        try:
            observed_parent_id = str(json.loads(idx_path.read_text(encoding="utf-8")).get("build_id") or "")
        except Exception:  # noqa: BLE001
            observed_parent_id = ""
    expected_parent_id = observed_parent_id if args.expected_parent_build_id is None else str(args.expected_parent_build_id)

    prior_carry: list[Any] = []
    preserve_old = False
    is_incremental = bool(args.incremental) and (not bool(args.full_rebuild))
    if is_incremental:
        plan = _compute_incremental_plan(
            args.out_dir,
            target_end_date=target_end,
            cal=cal,
            force_rebuild_end=bool(args.force_rebuild_end),
        )
        if plan["noop"]:
            print(json.dumps({"ok": True, "changed": False, "reason": plan["reason"], "parent_build_id": observed_parent_id}, ensure_ascii=False))
            return 0
        start_date = plan["start_date"]
        end_date = plan["end_date"]
        prior_carry = plan["prior_carry_over"]
        preserve_old = idx_path.exists()
    else:
        end_date = target_end
        if args.start.strip():
            start_date = args.start.strip()
        else:
            start_date = (date.fromisoformat(end_date) - timedelta(days=365)).isoformat()

    carry_codes = {str(item[0]) if isinstance(item, (list, tuple)) else str(item) for item in prior_carry}

    try:
        if args.loader == "baostock":
            loader = BaostockDataLoader(cache_dir=DEFAULT_CACHE_DIR)
            dataset = loader.load_dataset(start_date=start_date, end_date=end_date, cal=cal, max_stocks=args.max_stocks)
        else:
            loader = HttpBacktestDataLoader(
                cache_dir=DEFAULT_CACHE_DIR / "tx_newfqkline",
                max_workers=args.workers,
                max_qps=args.max_qps,
            )
            dataset = loader.load_dataset(
                start_date=start_date,
                end_date=end_date,
                cal=cal,
                max_stocks=args.max_stocks,
                extra_codes=carry_codes,
                verify_with_sohu=not args.skip_sohu_check,
                fetch_cninfo_events=not args.skip_cninfo,
            )

        # UNCONDITIONAL full-date multi-universe coverage & benchmark integrity gate (explicit --date CANNOT bypass!)
        sim_days_window = [d for d in dataset.trading_days if start_date <= d <= end_date]
        cov_report = validate_dataset_coverage_and_integrity(
            trading_days=sim_days_window,
            raw_bars=dataset.raw_bars,
            benchmarks=dataset.benchmarks,
            ipo_dates=dataset.ipo_dates,
            delist_dates=dataset.delist_dates,
            required_holding_codes=carry_codes,
        )
        if not cov_report["ok"]:
            raise RuntimeError(f"全日期质量门禁未通过 ({len(cov_report['errors'])} 项): {'; '.join(cov_report['errors'][:5])}")

        now_bj = now_beijing()
        build_id = f"{now_bj.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        version = build_id
        full_pack = extract_backtest_pack(
            dataset,
            start_date=start_date,
            end_date=end_date,
            score_benchmark_code="000001",
            settings_cfg=settings,
            account_cfg=account_cfg,
            cal=cal,
            extra_codes=carry_codes,
        )
        index_obj, shards = split_pack_into_monthly_shards(
            full_pack,
            version=version,
            build_id=build_id,
            prior_carry_over=prior_carry,
            updated_at_bj=now_bj.strftime("%Y-%m-%d %H:%M:%S"),
        )
        size_report = _verify_shards_parity(
            full_pack,
            index_obj,
            shards,
            account_cfg=account_cfg,
            settings=settings,
        )

        # Incremental full-directory simulation check before writing
        if preserve_old and idx_path.exists():
            old_idx = json.loads(idx_path.read_text(encoding="utf-8"))
            combined_shards: dict[str, dict[str, Any]] = {}
            combined_meta_map: dict[str, dict[str, Any]] = {}
            for m in old_idx.get("months") or []:
                ym = str(m["ym"])
                if ym not in shards:
                    fp = args.out_dir / str(m["file"])
                    if fp.exists():
                        combined_shards[ym] = json.loads(fp.read_text(encoding="utf-8"))
                        combined_meta_map[ym] = dict(m)
            for m in index_obj.get("months") or []:
                ym = str(m["ym"])
                combined_meta_map[ym] = dict(m)
            combined_shards.update(shards)
            keep_yms = sorted(combined_shards.keys())[-args.keep_months :]
            combined_shards = {ym: combined_shards[ym] for ym in keep_yms}
            sim_idx = dict(index_obj)
            sim_idx["months"] = [combined_meta_map[ym] for ym in keep_yms]
            merged_all = merge_monthly_shards(sim_idx, combined_shards)
            for cap in SANITY_CAPITALS:
                for em, xm in (("close_t", "close_t"), ("open_t1", "open_t1")):
                    run_pack_backtest_simulation(
                        merged_all,
                        initial_capital=cap,
                        entry_mode=em,
                        exit_mode=xm,
                        account_cfg=account_cfg,
                        settings_cfg=settings,
                    )

        written_paths: list[str] = []
        research_out_dir = ""
        if not args.dry_run:
            paths = write_monthly_shards(
                args.out_dir,
                index_obj,
                shards,
                keep_months=args.keep_months,
                preserve_existing_unmodified=preserve_old,
                build_id=build_id,
                expected_parent_build_id=expected_parent_id,
            )
            written_paths = [str(p) for p in paths]
            # Final reload + SHA-256 + 4-cell smoke verification on disk
            _, disk_pack = load_monthly_shards(args.out_dir, verify_checksums=True)
            for em, xm in (("close_t", "close_t"), ("open_t1", "open_t1")):
                run_pack_backtest_simulation(
                    disk_pack,
                    initial_capital=20000.0,
                    entry_mode=em,
                    exit_mode=xm,
                    account_cfg=account_cfg,
                    settings_cfg=settings,
                )

            if args.research_dir is not None:
                strat_ver = compute_strategy_rule_version(settings, account_cfg)["strategy_rule_version"]
                res_ds = extract_research_dataset(
                    dataset,
                    start_date=start_date,
                    end_date=end_date,
                    build_id=build_id,
                    score_benchmark_code="000001",
                    settings_cfg=settings,
                    account_cfg=account_cfg,
                    cal=cal,
                )
                rdir = _write_research_dataset(
                    args.research_dir,
                    research_obj=res_ds,
                    coverage_report=cov_report,
                    strategy_rule_version=strat_ver,
                )
                research_out_dir = str(rdir)

            if args.git_push:
                rel_out = str(args.out_dir.resolve().relative_to(REPO_ROOT.resolve())).replace("\\", "/")
                git_commit_and_push(
                    repo_root=REPO_ROOT,
                    paths_to_add=[rel_out],
                    commit_msg=f"data(backtest): publish immutable shards {build_id} through {end_date}",
                )

        print(
            json.dumps(
                {
                    "ok": True,
                    "changed": True,
                    "build_id": build_id,
                    "parent_build_id": observed_parent_id,
                    "dry_run": bool(args.dry_run),
                    "incremental": is_incremental,
                    "full_rebuild": bool(args.full_rebuild),
                    "start_date": start_date,
                    "end_date": end_date,
                    "days_checked": cov_report["days_checked"],
                    "rebuilt_months": sorted(shards.keys()),
                    "written_count": len(written_paths),
                    "research_dir": research_out_dir,
                    "size_report": size_report,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    except CASConflictError as exc:
        print(json.dumps({"ok": False, "cas_conflict": True, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
