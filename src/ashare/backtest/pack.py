"""Monthly shard splitting, immutable versioned paths (v/<build_id>/), SHA-256 checksums, and parent-version CAS publishing."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any, Mapping

from ashare.config import now_beijing
from ashare.sources.market import calc_limit_prices

SCHEMA_VERSION = 1
_YM_RE = re.compile(r"^\d{4}-\d{2}$")


class CASConflictError(RuntimeError):
    """Raised when optimistic parent-version CAS detects a newer published index.json."""


class ShardIntegrityError(ValueError):
    """Raised on cross-version shard mixing or SHA-256 checksum corruption."""


def _serialize_compact_bytes(obj: Mapping[str, Any]) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_compact_json(path: Path, obj: Mapping[str, Any]) -> tuple[Path, str]:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = _serialize_compact_bytes(obj)
    digest = _sha256_bytes(raw)
    tmp = path.with_name(f"{path.name}.tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, path)
    return path, digest


def _normalize_carry_over_input(
    prior_carry_over: list[Any] | Mapping[str, int] | None,
) -> dict[str, int]:
    out: dict[str, int] = {}
    if not prior_carry_over:
        return out
    if isinstance(prior_carry_over, Mapping):
        for k, v in prior_carry_over.items():
            out[str(k)] = max(int(v), 0)
        return out
    for item in prior_carry_over:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            out[str(item[0])] = max(int(item[1]), 0)
        elif isinstance(item, str):
            out[item] = 0
    return out


def split_pack_into_monthly_shards(
    pack: Mapping[str, Any],
    *,
    version: str,
    build_id: str | None = None,
    prior_carry_over: list[Any] | Mapping[str, int] | None = None,
    updated_at_bj: str | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Split a unified backtest pack into contiguous monthly shards with immutable v/<build_id>/<ym>.json paths & SHA-256."""
    days: list[str] = list(pack.get("days") or [])
    if not days:
        raise ValueError("pack.days 不能为空")

    eff_build_id = str(build_id or version).strip()
    sentiment: list[float] = list(pack.get("sentiment") or [])
    market_regime_all: list[int] = list(pack.get("market_regime") or [])
    has_regime = len(market_regime_all) == len(days)
    benchmarks: Mapping[str, list[float]] = pack.get("benchmarks") or {}
    stocks_all: Mapping[str, str] = pack.get("stocks") or {}
    daily_candidates: list[list[list[Any]]] = list(pack.get("daily_candidates") or [])
    bars_all: Mapping[str, list[list[Any]]] = pack.get("bars") or {}
    divs_all: Mapping[str, list[list[Any]]] = pack.get("dividends") or {}
    max_hold = int(pack.get("max_hold_trading_days", 0))
    strategy = dict(pack.get("strategy") or {})
    st_change_date = str(strategy.get("st_limit_change_date") or "2026-07-06")

    ym_order: list[str] = []
    ym_global_indices: dict[str, list[int]] = {}
    for g_idx, d in enumerate(days):
        ym = d[:7]
        if ym not in ym_global_indices:
            ym_order.append(ym)
            ym_global_indices[ym] = []
        ym_global_indices[ym].append(g_idx)

    bars_by_code_day: dict[str, dict[int, list[Any]]] = {}
    for code, blist in bars_all.items():
        bars_by_code_day[str(code)] = {int(b[0]): b for b in blist}

    divs_by_code_day: dict[str, dict[int, list[Any]]] = {}
    for code, dlist in divs_all.items():
        divs_by_code_day[str(code)] = {int(dv[0]): dv for dv in dlist}

    cur_carry: dict[str, int] = _normalize_carry_over_input(prior_carry_over)
    shards: dict[str, dict[str, Any]] = {}
    months_meta: list[dict[str, Any]] = []

    for ym in ym_order:
        g_indices = ym_global_indices[ym]
        n_m = len(g_indices)
        m_days = [days[g] for g in g_indices]
        m_sent = [sentiment[g] for g in g_indices]
        m_regime = [int(market_regime_all[g]) for g in g_indices] if has_regime else []
        m_bench = {bc: [float(vals[g]) for g in g_indices] for bc, vals in benchmarks.items()}
        m_cands = [daily_candidates[g] for g in g_indices]

        first_cand_loc: dict[str, int] = {}
        last_cand_loc: dict[str, int] = {}
        cand_locs_by_code: dict[str, set[int]] = {}
        for loc, clist in enumerate(m_cands):
            for c in clist:
                code = str(c[0])
                if code not in first_cand_loc:
                    first_cand_loc[code] = loc
                last_cand_loc[code] = loc
                cand_locs_by_code.setdefault(code, set()).add(loc)

        start_loc_by_code: dict[str, int] = {}
        for code in cur_carry:
            start_loc_by_code[code] = 0
        for code, floc in first_cand_loc.items():
            start_loc_by_code[code] = min(start_loc_by_code[code], floc) if code in start_loc_by_code else floc

        m_stocks: dict[str, str] = {}
        m_bars: dict[str, list[list[Any]]] = {}
        m_divs: dict[str, list[list[Any]]] = {}
        next_carry: dict[str, int] = {}
        last_loc = n_m - 1
        last_date = m_days[last_loc]

        for code in sorted(start_loc_by_code):
            sloc = start_loc_by_code[code]
            m_stocks[code] = str(stocks_all.get(code) or code)
            c_bars_map = bars_by_code_day.get(code) or {}
            c_divs_map = divs_by_code_day.get(code) or {}

            out_bars: list[list[Any]] = []
            for loc in range(sloc, n_m):
                g = g_indices[loc]
                b = c_bars_map.get(g)
                if b is not None:
                    out_bars.append([loc, b[1], b[2], b[3], b[4], b[5], b[6], b[7]])
            if out_bars:
                m_bars[code] = out_bars

            out_divs: list[list[Any]] = []
            for loc in range(sloc, n_m):
                g = g_indices[loc]
                dv = c_divs_map.get(g)
                if dv is not None:
                    out_divs.append([loc, dv[1], dv[2]])
            if out_divs:
                m_divs[code] = out_divs

            ma10_exit_enabled = bool((pack.get("strategy") or {}).get("ma10_exit_enabled", True))
            if max_hold == 0:
                alive = code in cur_carry
                t1_day0_locked = cur_carry.get(code, 0) == 1
                clocs = cand_locs_by_code.get(code, set())
                bar_by_loc = {int(b[0]): b for b in out_bars}
                for loc in range(sloc, n_m):
                    if alive and not (loc == 0 and t1_day0_locked):
                        b = bar_by_loc.get(loc)
                        if b is not None:
                            flags = int(b[7])
                            if (flags & 1) and not (flags & 16):
                                is_st = bool(flags & 2)
                                close_p = float(b[4])
                                pc = float(b[5])
                                raw_ma10 = float(b[6])
                                ld, _ = calc_limit_prices(pc, code, is_st=is_st, trade_date=m_days[loc], st_change_date=st_change_date)
                                closed_ld = ld > 0 and close_p <= ld + 1e-6
                                # If exit_mode == "open_t1", a break on last_loc rolls over to next month's Day 0!
                                if ma10_exit_enabled and (not closed_ld) and raw_ma10 > 0 and close_p < raw_ma10 and loc < last_loc:
                                    alive = False
                    if (loc in clocs) or ((loc - 1) in clocs):
                        alive = True
                if alive:
                    next_carry[code] = 1 if (last_loc in clocs) else 0
            else:
                rem_new = max(0, (last_cand_loc[code] + 1 + max_hold) - last_loc) if code in last_cand_loc else 0
                rem_prev = max(0, cur_carry[code] - n_m) if code in cur_carry else 0
                rem = max(rem_new, rem_prev)

                last_bar = out_bars[-1] if (out_bars and out_bars[-1][0] == last_loc) else None
                need_rollover_carry = False
                if last_bar is not None:
                    flags = int(last_bar[7])
                    is_trading = bool(flags & 1)
                    is_st = bool(flags & 2)
                    if not is_trading or bool(flags & 16):
                        need_rollover_carry = True
                    else:
                        close_p = float(last_bar[4])
                        pc = float(last_bar[5])
                        ld, _ = calc_limit_prices(pc, code, is_st=is_st, trade_date=last_date, st_change_date=st_change_date)
                        if ld > 0 and close_p <= ld + 1e-6:
                            need_rollover_carry = True

                if rem > 0 or need_rollover_carry:
                    next_carry[code] = rem

        carry_list = [[c, next_carry[c]] for c in sorted(next_carry)]
        shard_obj: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "ym": ym,
            "version": version,
            "build_id": eff_build_id,
            "days": m_days,
            "sentiment": m_sent,
            "benchmarks": m_bench,
            "stocks": m_stocks,
            "daily_candidates": m_cands,
            "bars": m_bars,
            "dividends": m_divs,
            "carry_over": carry_list,
        }
        if has_regime:
            shard_obj["market_regime"] = m_regime
        digest = _sha256_bytes(_serialize_compact_bytes(shard_obj))
        shards[ym] = shard_obj
        months_meta.append(
            {
                "ym": ym,
                "start_date": m_days[0],
                "end_date": m_days[-1],
                "days": n_m,
                "version": version,
                "build_id": eff_build_id,
                "file": f"v/{eff_build_id}/{ym}.json",
                "sha256": digest,
            }
        )
        cur_carry = next_carry

    index_obj: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "build_id": eff_build_id,
        "updated_at_bj": updated_at_bj or now_beijing().strftime("%Y-%m-%d %H:%M:%S"),
        "start_date": days[0],
        "end_date": days[-1],
        "score_benchmark": str(pack.get("score_benchmark") or "000001"),
        "max_hold_trading_days": max_hold,
        "strategy": strategy,
        "trading_days": days,
        "months": months_meta,
    }
    return index_obj, shards


def merge_monthly_shards(
    index: Mapping[str, Any],
    shards: list[Mapping[str, Any]] | Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Merge contiguous monthly shards in ascending ym order while strictly rejecting cross-version mixes."""
    if isinstance(shards, Mapping):
        ordered = [shards[ym] for ym in sorted(shards.keys())]
    else:
        ordered = sorted(shards, key=lambda s: str(s.get("ym", "")))

    if not ordered:
        raise ValueError("待合并的月度分片列表不能为空")

    idx_months_meta = list(index.get("months") or [])
    idx_yms = [str(m["ym"]) for m in idx_months_meta]
    meta_by_ym = {str(m["ym"]): m for m in idx_months_meta}
    shard_yms = [str(s.get("ym", "")) for s in ordered]
    if idx_yms:
        positions = [idx_yms.index(ym) for ym in shard_yms if ym in idx_yms]
        if len(positions) != len(shard_yms):
            raise ValueError(f"分片月份 {shard_yms} 不在索引列表 {idx_yms} 中")
        expected_slice = idx_yms[min(positions) : max(positions) + 1]
        if shard_yms != expected_slice:
            raise ValueError(f"月度分片不连续：期望 {expected_slice}，实际 {shard_yms}")

        for sh in ordered:
            ym = str(sh.get("ym", ""))
            meta = meta_by_ym.get(ym) or {}
            exp_build = str(meta.get("build_id") or "")
            got_build = str(sh.get("build_id") or "")
            if exp_build and got_build != exp_build:
                raise ShardIntegrityError(f"SHARD_VERSION_MISMATCH: {ym} 期望 build_id={exp_build}，实际={got_build or '缺失'}")
            exp_ver = str(meta.get("version") or "")
            got_ver = str(sh.get("version") or "")
            if exp_ver and got_ver and got_ver != exp_ver:
                raise ShardIntegrityError(f"SHARD_VERSION_MISMATCH: {ym} 期望 version={exp_ver}，实际={got_ver}")

    days: list[str] = []
    sentiment: list[float] = []
    market_regime: list[int] = []
    all_have_regime = True
    benchmarks: dict[str, list[float]] = {}
    stocks: dict[str, str] = {}
    daily_candidates: list[list[list[Any]]] = []
    bars: dict[str, list[list[Any]]] = {}
    dividends: dict[str, list[list[Any]]] = {}

    day_offset = 0
    for sh in ordered:
        sh_days = list(sh.get("days") or [])
        days.extend(sh_days)
        sentiment.extend(sh.get("sentiment") or [])
        sh_reg = sh.get("market_regime")
        if isinstance(sh_reg, list) and len(sh_reg) == len(sh_days):
            market_regime.extend(int(x) for x in sh_reg)
        else:
            all_have_regime = False
        daily_candidates.extend(sh.get("daily_candidates") or [])

        for bc, vals in (sh.get("benchmarks") or {}).items():
            benchmarks.setdefault(str(bc), []).extend(float(v) for v in vals)

        for code, name in (sh.get("stocks") or {}).items():
            if name or str(code) not in stocks:
                stocks[str(code)] = str(name or code)

        for code, blist in (sh.get("bars") or {}).items():
            dst = bars.setdefault(str(code), [])
            for b in blist:
                dst.append([int(b[0]) + day_offset, b[1], b[2], b[3], b[4], b[5], b[6], b[7]])

        for code, dlist in (sh.get("dividends") or {}).items():
            dst_d = dividends.setdefault(str(code), [])
            for dv in dlist:
                dst_d.append([int(dv[0]) + day_offset, dv[1], dv[2]])

        day_offset += len(sh_days)

    merged_out: dict[str, Any] = {
        "schema_version": int(index.get("schema_version") or SCHEMA_VERSION),
        "build_id": str(index.get("build_id") or ""),
        "start_date": days[0] if days else "",
        "end_date": days[-1] if days else "",
        "score_benchmark": str(index.get("score_benchmark") or "000001"),
        "max_hold_trading_days": int(index.get("max_hold_trading_days", 0)),
        "strategy": dict(index.get("strategy") or {}),
        "days": days,
        "sentiment": sentiment,
        "benchmarks": benchmarks,
        "stocks": stocks,
        "daily_candidates": daily_candidates,
        "bars": bars,
        "dividends": dividends,
    }
    if all_have_regime and len(market_regime) == len(days):
        merged_out["market_regime"] = market_regime
    return merged_out


def write_monthly_shards(
    out_dir: Path,
    index: Mapping[str, Any],
    shards: Mapping[str, Mapping[str, Any]],
    *,
    keep_months: int = 13,
    preserve_existing_unmodified: bool = False,
    build_id: str | None = None,
    expected_parent_build_id: str | None = None,
    keep_generations: int = 2,
    _fail_before_index_flip: bool = False,
) -> list[Path]:
    """Write immutable v/<build_id>/<ym>.json shards with SHA-256 + optimistic parent-version CAS index swap."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    idx_path = out_dir / "index.json"

    eff_build_id = str(build_id or index.get("build_id") or now_beijing().strftime("%Y%m%d-%H%M%S")).strip()
    old_idx: dict[str, Any] = {}
    if idx_path.exists():
        old_idx = json.loads(idx_path.read_text(encoding="utf-8"))
    old_build_id = str(old_idx.get("build_id") or "")

    # Pre-check CAS before writing shards
    if expected_parent_build_id is not None and old_build_id != str(expected_parent_build_id):
        raise CASConflictError(
            f"CAS 冲突：远端/磁盘 index.json 当前 build_id='{old_build_id}' != expected_parent_build_id='{expected_parent_build_id}'，中止覆盖"
        )

    existing_months: dict[str, dict[str, Any]] = {}
    existing_days_by_ym: dict[str, list[str]] = {}
    if preserve_existing_unmodified and old_idx:
        for m in old_idx.get("months") or []:
            ym = str(m["ym"])
            fp = out_dir / str(m["file"])
            if fp.exists():
                existing_months[ym] = dict(m)
                sh_doc = json.loads(fp.read_text(encoding="utf-8"))
                existing_days_by_ym[ym] = list(sh_doc.get("days") or [])

    all_months_meta: dict[str, dict[str, Any]] = dict(existing_months)
    all_days_by_ym: dict[str, list[str]] = dict(existing_days_by_ym)

    for m in index.get("months") or []:
        ym = str(m["ym"])
        m_copy = dict(m)
        m_copy["build_id"] = str(m_copy.get("build_id") or eff_build_id)
        m_copy["file"] = f"v/{eff_build_id}/{ym}.json"
        all_months_meta[ym] = m_copy
        if ym in shards:
            all_days_by_ym[ym] = list(shards[ym].get("days") or [])

    sorted_yms = sorted(all_months_meta.keys())
    keep_yms = sorted_yms[-keep_months:] if (keep_months > 0 and len(sorted_yms) > keep_months) else sorted_yms

    # 1. Stage immutable shards under v/<eff_build_id>/ FIRST (old index.json stays untouched!)
    ver_dir = out_dir / "v" / eff_build_id
    for ym in keep_yms:
        if ym in shards:
            sh_out = dict(shards[ym])
            sh_out["build_id"] = eff_build_id
            fp, digest = _write_compact_json(ver_dir / f"{ym}.json", sh_out)
            all_months_meta[ym]["file"] = f"v/{eff_build_id}/{ym}.json"
            all_months_meta[ym]["build_id"] = eff_build_id
            all_months_meta[ym]["sha256"] = digest
            written.append(fp)

    if _fail_before_index_flip:
        raise RuntimeError("SIMULATED_UPLOAD_ABORT: failed before atomic index.json flip")

    # 2. Final CAS check immediately before atomic index.json swap (catches concurrent winner!)
    if expected_parent_build_id is not None:
        latest_disk_id = ""
        if idx_path.exists():
            latest_disk_id = str(json.loads(idx_path.read_text(encoding="utf-8")).get("build_id") or "")
        if latest_disk_id != str(expected_parent_build_id):
            if eff_build_id != latest_disk_id:
                shutil.rmtree(ver_dir, ignore_errors=True)
            raise CASConflictError(
                f"CAS 提交前冲突：index.json 已被更新为 '{latest_disk_id}' != '{expected_parent_build_id}'，已清理暂存目录"
            )

    merged_days: list[str] = []
    final_months: list[dict[str, Any]] = []
    for ym in keep_yms:
        final_months.append(all_months_meta[ym])
        merged_days.extend(all_days_by_ym.get(ym) or [])

    prev_gens = [str(g) for g in (old_idx.get("generation_history") or []) if g]
    if old_build_id and old_build_id not in prev_gens:
        prev_gens.append(old_build_id)
    if eff_build_id not in prev_gens:
        prev_gens.append(eff_build_id)
    kept_gens = prev_gens[-max(keep_generations, 1) :]

    final_index = {
        "schema_version": int(index.get("schema_version") or SCHEMA_VERSION),
        "build_id": eff_build_id,
        "parent_build_id": old_build_id,
        "generation_history": kept_gens,
        "updated_at_bj": str(index.get("updated_at_bj") or now_beijing().strftime("%Y-%m-%d %H:%M:%S")),
        "start_date": merged_days[0] if merged_days else str(index.get("start_date") or ""),
        "end_date": merged_days[-1] if merged_days else str(index.get("end_date") or ""),
        "score_benchmark": str(index.get("score_benchmark") or "000001"),
        "max_hold_trading_days": int(index.get("max_hold_trading_days", 0)),
        "strategy": dict(index.get("strategy") or {}),
        "trading_days": merged_days,
        "months": final_months,
    }
    idx_written, _ = _write_compact_json(idx_path, final_index)
    written.append(idx_written)

    # 3. Prune obsolete v/<old>/ dirs (NEVER delete active referenced dirs or previous generation!) & legacy flat YYYY-MM.json
    referenced_dirs: set[str] = set(kept_gens)
    for m in final_months:
        rel = str(m.get("file") or "")
        if rel.startswith("v/") and rel.count("/") >= 2:
            referenced_dirs.add(rel.split("/")[1])
    v_root = out_dir / "v"
    if v_root.exists():
        for d in v_root.iterdir():
            if d.is_dir() and d.name not in referenced_dirs:
                shutil.rmtree(d, ignore_errors=True)
    for fp in out_dir.glob("*.json"):
        if _YM_RE.match(fp.stem):
            try:
                fp.unlink()
            except OSError:
                pass
    keep_set = set(keep_yms)
    if ver_dir.exists():
        for fp in ver_dir.glob("*.json"):
            if _YM_RE.match(fp.stem) and fp.stem not in keep_set:
                try:
                    fp.unlink()
                except OSError:
                    pass
    return written


def load_monthly_shards(
    out_dir: Path,
    *,
    start_date: str = "",
    end_date: str = "",
    verify_checksums: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Load index.json, verify SHA-256 checksums, and merge contiguous monthly shards overlapping [start_date, end_date]."""
    idx_path = out_dir / "index.json"
    if not idx_path.exists():
        raise FileNotFoundError(f"缺少回测分片索引: {idx_path}")
    index = json.loads(idx_path.read_text(encoding="utf-8"))
    months = list(index.get("months") or [])
    selected_meta: list[dict[str, Any]] = []
    for m in months:
        m_start = str(m.get("start_date") or "")
        m_end = str(m.get("end_date") or "")
        if start_date and m_end < start_date:
            continue
        if end_date and m_start > end_date:
            continue
        selected_meta.append(m)
    if not selected_meta:
        raise ValueError(f"区间 [{start_date}, {end_date}] 未覆盖任何月度分片")

    loaded_shards: list[dict[str, Any]] = []
    for m in selected_meta:
        fp = out_dir / str(m["file"])
        if not fp.exists():
            raise FileNotFoundError(f"缺少回测分片文件: {fp}")
        raw_bytes = fp.read_bytes()
        exp_sha = str(m.get("sha256") or "")
        if verify_checksums and exp_sha:
            got_sha = _sha256_bytes(raw_bytes)
            if got_sha != exp_sha:
                raise ShardIntegrityError(f"SHARD_CHECKSUM_MISMATCH: {m['file']} 期望 {exp_sha[:12]}，实际 {got_sha[:12]}")
        loaded_shards.append(json.loads(raw_bytes.decode("utf-8")))
    return index, merge_monthly_shards(index, loaded_shards)
