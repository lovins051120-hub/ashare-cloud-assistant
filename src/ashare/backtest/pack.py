"""Monthly shard splitting, merging, persistence, and rolling pruning for mobile PWA backtesting."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping

from ashare.config import now_beijing
from ashare.sources.market import calc_limit_prices

SCHEMA_VERSION = 1
_YM_RE = re.compile(r"^\d{4}-\d{2}$")


def _write_compact_json(path: Path, obj: Mapping[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    return path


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
    prior_carry_over: list[Any] | Mapping[str, int] | None = None,
    updated_at_bj: str | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Split a unified backtest pack into contiguous monthly shards with full-month bars & stateful carry_over.

    Every candidate stock keeps ALL bars from its first candidate day in the month through month-end;
    every carried-over stock keeps ALL bars from localDayIdx=0 through month-end.
    """
    days: list[str] = list(pack.get("days") or [])
    if not days:
        raise ValueError("pack.days 不能为空")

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

    # Group global day indices by YYYY-MM preserving ascending order
    ym_order: list[str] = []
    ym_global_indices: dict[str, list[int]] = {}
    for g_idx, d in enumerate(days):
        ym = d[:7]
        if ym not in ym_global_indices:
            ym_order.append(ym)
            ym_global_indices[ym] = []
        ym_global_indices[ym].append(g_idx)

    # Index bars & dividends per stock by global dayIdx for O(1) lookup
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
        g_to_local = {g: loc for loc, g in enumerate(g_indices)}
        m_days = [days[g] for g in g_indices]
        m_sent = [sentiment[g] for g in g_indices]
        m_regime = [int(market_regime_all[g]) for g in g_indices] if has_regime else []
        m_bench = {bc: [float(vals[g]) for g in g_indices] for bc, vals in benchmarks.items()}
        m_cands = [daily_candidates[g] for g in g_indices]

        # Track candidate local day indices for every stock appearing this month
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

        # Required codes for this month: all carried-over stocks (from localDayIdx=0) + this month's candidates (from first_cand_loc)
        start_loc_by_code: dict[str, int] = {}
        for code in cur_carry:
            start_loc_by_code[code] = 0
        for code, floc in first_cand_loc.items():
            if code in start_loc_by_code:
                start_loc_by_code[code] = min(start_loc_by_code[code], floc)
            else:
                start_loc_by_code[code] = floc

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

            # Compute stateful carry_over for next month
            ma10_exit_enabled = bool((pack.get("strategy") or {}).get("ma10_exit_enabled", True))
            if max_hold == 0:
                # Exact MA10-survival reachability for unlimited holding period
                alive = code in cur_carry
                t1_day0_locked = cur_carry.get(code, 0) == 1
                clocs = cand_locs_by_code.get(code, set())
                bar_by_loc = {int(b[0]): b for b in out_bars}
                for loc in range(sloc, n_m):
                    if alive and not (loc == 0 and t1_day0_locked):
                        b = bar_by_loc.get(loc)
                        if b is not None:
                            flags = int(b[7])
                            if flags & 1:
                                is_st = bool(flags & 2)
                                close_p = float(b[4])
                                pc = float(b[5])
                                raw_ma10 = float(b[6])
                                ld, _ = calc_limit_prices(pc, code, is_st=is_st, trade_date=m_days[loc], st_change_date=st_change_date)
                                closed_ld = ld > 0 and close_p <= ld + 1e-6
                                if ma10_exit_enabled and (not closed_ld) and raw_ma10 > 0 and close_p < raw_ma10:
                                    alive = False
                    if (loc in clocs) or ((loc - 1) in clocs):
                        alive = True
                if alive:
                    next_carry[code] = 1 if (last_loc in clocs) else 0
            else:
                rem_new = 0
                if code in last_cand_loc:
                    rem_new = max(0, (last_cand_loc[code] + 1 + max_hold) - last_loc)
                rem_prev = 0
                if code in cur_carry:
                    rem_prev = max(0, cur_carry[code] - n_m)
                rem = max(rem_new, rem_prev)

                last_bar = out_bars[-1] if (out_bars and out_bars[-1][0] == last_loc) else None
                need_rollover_carry = False
                if last_bar is not None:
                    flags = int(last_bar[7])
                    is_trading = bool(flags & 1)
                    is_st = bool(flags & 2)
                    if not is_trading:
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
        shards[ym] = shard_obj
        months_meta.append(
            {
                "ym": ym,
                "start_date": m_days[0],
                "end_date": m_days[-1],
                "days": n_m,
                "version": version,
                "file": f"{ym}.json",
            }
        )
        cur_carry = next_carry

    index_obj: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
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
    """Merge contiguous monthly shards in ascending ym order into a unified in-memory backtest pack."""
    if isinstance(shards, Mapping):
        ordered = [shards[ym] for ym in sorted(shards.keys())]
    else:
        ordered = sorted(shards, key=lambda s: str(s.get("ym", "")))

    if not ordered:
        raise ValueError("待合并的月度分片列表不能为空")

    # Verify contiguity against index['months'] when available
    idx_yms = [str(m["ym"]) for m in (index.get("months") or [])]
    shard_yms = [str(s.get("ym", "")) for s in ordered]
    if idx_yms:
        positions = [idx_yms.index(ym) for ym in shard_yms if ym in idx_yms]
        if len(positions) != len(shard_yms):
            raise ValueError(f"分片月份 {shard_yms} 不在索引列表 {idx_yms} 中")
        expected_slice = idx_yms[min(positions) : max(positions) + 1]
        if shard_yms != expected_slice:
            raise ValueError(f"月度分片不连续：期望 {expected_slice}，实际 {shard_yms}")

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
) -> list[Path]:
    """Write monthly shard JSONs + index.json, preserving untouched old shards if requested and pruning beyond keep_months."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    existing_months: dict[str, dict[str, Any]] = {}
    existing_days_by_ym: dict[str, list[str]] = {}
    idx_path = out_dir / "index.json"
    if preserve_existing_unmodified and idx_path.exists():
        old_idx = json.loads(idx_path.read_text(encoding="utf-8"))
        for m in old_idx.get("months") or []:
            ym = str(m["ym"])
            fp = out_dir / str(m["file"])
            if fp.exists():
                existing_months[ym] = dict(m)
                sh_doc = json.loads(fp.read_text(encoding="utf-8"))
                existing_days_by_ym[ym] = list(sh_doc.get("days") or [])

    # Merge new shards over existing metadata
    all_months_meta: dict[str, dict[str, Any]] = dict(existing_months)
    all_days_by_ym: dict[str, list[str]] = dict(existing_days_by_ym)

    for m in index.get("months") or []:
        ym = str(m["ym"])
        all_months_meta[ym] = dict(m)
        if ym in shards:
            all_days_by_ym[ym] = list(shards[ym].get("days") or [])

    sorted_yms = sorted(all_months_meta.keys())
    if keep_months > 0 and len(sorted_yms) > keep_months:
        drop_yms = sorted_yms[:-keep_months]
        keep_yms = sorted_yms[-keep_months:]
        for dy in drop_yms:
            all_months_meta.pop(dy, None)
            all_days_by_ym.pop(dy, None)
            old_fp = out_dir / f"{dy}.json"
            if old_fp.exists():
                old_fp.unlink()
    else:
        keep_yms = sorted_yms

    # Also prune any stray YYYY-MM.json files outside keep_yms
    keep_set = set(keep_yms)
    for fp in out_dir.glob("*.json"):
        if _YM_RE.match(fp.stem) and fp.stem not in keep_set:
            fp.unlink()

    # Write only shards present in `shards` and kept in `keep_set`
    for ym in keep_yms:
        if ym in shards:
            written.append(_write_compact_json(out_dir / f"{ym}.json", shards[ym]))

    merged_days: list[str] = []
    final_months: list[dict[str, Any]] = []
    for ym in keep_yms:
        final_months.append(all_months_meta[ym])
        merged_days.extend(all_days_by_ym.get(ym) or [])

    final_index = {
        "schema_version": int(index.get("schema_version") or SCHEMA_VERSION),
        "updated_at_bj": str(index.get("updated_at_bj") or now_beijing().strftime("%Y-%m-%d %H:%M:%S")),
        "start_date": merged_days[0] if merged_days else str(index.get("start_date") or ""),
        "end_date": merged_days[-1] if merged_days else str(index.get("end_date") or ""),
        "score_benchmark": str(index.get("score_benchmark") or "000001"),
        "max_hold_trading_days": int(index.get("max_hold_trading_days", 0)),
        "strategy": dict(index.get("strategy") or {}),
        "trading_days": merged_days,
        "months": final_months,
    }
    written.append(_write_compact_json(idx_path, final_index))
    return written


def load_monthly_shards(
    out_dir: Path,
    *,
    start_date: str = "",
    end_date: str = "",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Load index.json and merge all monthly shards overlapping [start_date, end_date]."""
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
        loaded_shards.append(json.loads(fp.read_text(encoding="utf-8")))
    return index, merge_monthly_shards(index, loaded_shards)
