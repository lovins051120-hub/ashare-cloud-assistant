"""Full-day 1-minute OHLCV parser & strict chronological intraday matching simulator (minute_sim).

Empirically verified against Tencent `ifzq.gtimg.cn/appstock/app/kline/mkline?param=<sym>,m1,,260`,
Tencent `minute/query`, and Sina 5-minute bars (sh600000 & sz000001 on 2026-12-28):
- Raw Tencent m1 layout: [0]=YYYYMMDDHHMM, [1]=open, [2]=close, [3]=high, [4]=low, [5]=vol_lots
- Canonical layout after [0, 1, 3, 4, 2, 5]: [hhmm, open, high, low, close, vol_lots]
- 241 bars/day:
  - 0930 (1 bar): opening call auction summary (09:15-09:25)
  - 0931..1130 (120 bars): morning continuous auction, right-endpoint labeled (HHMM-1m, HHMM]
  - 1301..1457 (117 bars): afternoon continuous auction, right-endpoint labeled (NO 1300 bar!)
  - 1458, 1459, 1500 (3 bars): closing call auction (14:57-15:00); 1458/1459 may carry positive
    vendor volume (e.g. 1 or 98 lots) and MUST NEVER trigger continuous-auction fills.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ashare.engine.screener import classify_stop_exit
from ashare.sources.market import round_half_up


def _build_expected_m1_hhmms() -> tuple[str, ...]:
    out: list[str] = ["0930"]
    # Morning continuous: 09:31 .. 11:30 (120 bars)
    for m in range(9 * 60 + 31, 11 * 60 + 31):
        out.append(f"{m // 60:02d}{m % 60:02d}")
    # Afternoon continuous: 13:01 .. 14:57 (117 bars; NO 1300 bar)
    for m in range(13 * 60 + 1, 14 * 60 + 58):
        out.append(f"{m // 60:02d}{m % 60:02d}")
    # Closing call auction: 14:58, 14:59, 15:00 (3 bars)
    out.extend(["1458", "1459", "1500"])
    return tuple(out)


EXPECTED_M1_HHMMS: tuple[str, ...] = _build_expected_m1_hhmms()
EXPECTED_M1_SET: frozenset[str] = frozenset(EXPECTED_M1_HHMMS)
CONTINUOUS_M1_HHMMS: tuple[str, ...] = tuple(
    h for h in EXPECTED_M1_HHMMS if ("0931" <= h <= "1130") or ("1301" <= h <= "1457")
)
CONTINUOUS_M1_SET: frozenset[str] = frozenset(CONTINUOUS_M1_HHMMS)


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "" or val == "-":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _parse_ts_to_seconds(ts_bj: str) -> int:
    """Parse HH:MM:SS or HH:MM or HHMM into seconds since midnight."""
    s = str(ts_bj or "").strip()
    if " " in s:
        s = s.split(" ")[-1].strip()
    if len(s) == 4 and s.isdigit():
        hh, mm, ss = int(s[:2]), int(s[2:4]), 0
    else:
        parts = s.split(":")
        hh = int(parts[0]) if len(parts) > 0 and parts[0].isdigit() else 0
        mm = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        ss = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
    return hh * 3600 + mm * 60 + ss


def hhmm_to_time_bj(hhmm: str) -> str:
    s = str(hhmm or "").strip()
    if len(s) == 4 and s.isdigit():
        return f"{s[:2]}:{s[2:4]}:00"
    return s


def first_eligible_continuous_hhmm(effective_ts_bj: str) -> str | None:
    """Return right-endpoint HHMM of the first complete continuous-auction bar starting >= effective_ts_bj.

    Because bar HHMM covers (HHMM - 1min, HHMM]:
      - 14:40:59 -> next full bar starts at 14:41:00 -> right-endpoint '1442'
      - 14:40:00 -> next full bar starts at 14:40:00 -> right-endpoint '1441'
      - 12:54:00 -> afternoon opens 13:00:00 -> right-endpoint '1301'
      - 14:56:00 -> last continuous bar starts 14:56:00 -> right-endpoint '1457'
      - 14:56:01 -> None (no complete continuous bar remains before 14:57 closing auction)
    """
    sec = _parse_ts_to_seconds(effective_ts_bj)
    start_min = (sec + 59) // 60  # ceiling to whole minute
    if start_min <= 9 * 60 + 30:
        return "0931"
    if start_min <= 11 * 60 + 29:
        end_m = start_min + 1
        return f"{end_m // 60:02d}{end_m % 60:02d}"
    if start_min <= 13 * 60:
        return "1301"
    if start_min <= 14 * 60 + 56:
        end_m = start_min + 1
        return f"{end_m // 60:02d}{end_m % 60:02d}"
    return None


def _last_eligible_continuous_hhmm(exec_end_ts: str) -> str:
    """Convert execution end boundary (e.g. 13:15:00 or 14:56:00) into inclusive continuous HHMM."""
    sec = _parse_ts_to_seconds(exec_end_ts)
    end_min = sec // 60
    hhmm = f"{end_min // 60:02d}{end_min % 60:02d}"
    if hhmm > "1457":
        return "1457"
    return hhmm


def parse_tx_m1_rows(
    raw_rows: Sequence[Sequence[Any]],
    *,
    expected_trade_date: str,
    fetched_at_bj: str = "",
) -> dict[str, Any]:
    """Explicitly convert raw Tencent m1 rows [0,1,3,4,2,5] -> [hhmm, open, high, low, close, vol_lots]."""
    ymd = str(expected_trade_date or "").strip().replace("-", "")[:8]
    by_hhmm: dict[str, list[Any]] = {}
    filtered_raw: list[list[Any]] = []

    for row in raw_rows or []:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            continue
        ts_raw = str(row[0]).strip()
        if len(ts_raw) < 12 or ts_raw[:8] != ymd:
            continue
        hhmm = ts_raw[8:12]
        if hhmm not in EXPECTED_M1_SET:
            continue
        # Explicit column index mapping: raw [0]=ts, [1]=open, [2]=close, [3]=high, [4]=low, [5]=vol_lots
        op = round_half_up(_safe_float(row[1]), 4)
        cl = round_half_up(_safe_float(row[2]), 4)
        hi = round_half_up(_safe_float(row[3]), 4)
        lo = round_half_up(_safe_float(row[4]), 4)
        vol_lots = int(round(_safe_float(row[5])))

        if op <= 0 or cl <= 0 or hi <= 0 or lo <= 0:
            return {
                "ok": False,
                "error": f"非正价格({hhmm}): open={op}, high={hi}, low={lo}, close={cl}",
                "trade_date": expected_trade_date,
                "bars": [],
                "complete": False,
                "missing_hhmms": list(EXPECTED_M1_HHMMS),
                "fetched_at_bj": fetched_at_bj,
            }
        if lo > min(op, cl) + 1e-6 or hi < max(op, cl) - 1e-6 or lo > hi + 1e-6:
            return {
                "ok": False,
                "error": f"OHLC包络校验失败({hhmm}): open={op}, high={hi}, low={lo}, close={cl}",
                "trade_date": expected_trade_date,
                "bars": [],
                "complete": False,
                "missing_hhmms": list(EXPECTED_M1_HHMMS),
                "fetched_at_bj": fetched_at_bj,
            }
        by_hhmm[hhmm] = [hhmm, op, hi, lo, cl, max(vol_lots, 0)]
        filtered_raw.append(list(row[:6]))

    bars = [by_hhmm[h] for h in EXPECTED_M1_HHMMS if h in by_hhmm]
    missing = [h for h in EXPECTED_M1_HHMMS if h not in by_hhmm]
    zero_vol_cont = sum(1 for b in bars if b[0] in CONTINUOUS_M1_SET and int(b[5]) <= 0)
    total_vol = sum(int(b[5]) for b in bars)
    raw_sample = filtered_raw[:2] + (filtered_raw[-4:] if len(filtered_raw) > 2 else [])

    if not bars:
        status = "empty"
    elif total_vol == 0:
        status = "suspended_or_zero_vol"
    elif not missing:
        status = "complete"
    else:
        status = "partial"

    return {
        "ok": len(bars) > 0,
        "error": "" if bars else f"目标交易日 {expected_trade_date} 无有效1分钟K线",
        "trade_date": expected_trade_date,
        "bars": bars,
        "complete": len(missing) == 0,
        "missing_hhmms": missing,
        "zero_vol_continuous_count": zero_vol_cont,
        "total_vol_lots": total_vol,
        "status": status,
        "raw_sample": raw_sample,
        "fetched_at_bj": fetched_at_bj,
    }


def is_m1_day_complete(m1_bars: Sequence[Sequence[Any]] | None) -> bool:
    if not m1_bars:
        return False
    present = {str(b[0]) for b in m1_bars if len(b) >= 6}
    return "0930" in present and CONTINUOUS_M1_SET.issubset(present)


def bar_price_at_or_before(m1_bars: Sequence[Sequence[Any]] | None, target_hhmm: str) -> float | None:
    """Return closing price of the latest minute bar <= target_hhmm (never leaks later prices)."""
    if not m1_bars:
        return None
    best: float | None = None
    for b in m1_bars:
        if len(b) < 5:
            continue
        h = str(b[0])
        if h <= target_hhmm:
            px = float(b[4])
            if px > 0:
                best = px
        else:
            break
    return best


def resolve_order_fill_from_m1(
    m1_bars: Sequence[Sequence[Any]] | None,
    *,
    side: str,
    effective_start_ts: str,
    exec_end_ts: str,
    order_shares: int = 0,
    max_buy_price: float = 0.0,
    limit_down: float = 0.0,
    limit_up: float = 0.0,
    slip: float = 0.001,
    allow_open_auction: bool = False,
) -> dict[str, Any]:
    """Simulate a single BUY or SELL order against canonical m1 bars using next complete bar's open price."""
    if not m1_bars:
        return {
            "order_status": "MISSING_QUOTE",
            "pricing_basis": "insufficient_evidence",
            "reason": "缺少1分钟行情数据",
        }

    side_u = str(side).upper().strip()
    by_hhmm = {str(b[0]): b for b in m1_bars if len(b) >= 6}
    req_lots = max(1, int(order_shares) // 100) if int(order_shares) > 0 else 1

    candidate_hhmms: list[str] = []
    if allow_open_auction and "0930" in by_hhmm:
        candidate_hhmms.append("0930")

    start_h = first_eligible_continuous_hhmm(effective_start_ts)
    end_h = _last_eligible_continuous_hhmm(exec_end_ts)
    if start_h is not None and start_h <= end_h:
        for h in CONTINUOUS_M1_HHMMS:
            if start_h <= h <= end_h and h in by_hhmm:
                candidate_hhmms.append(h)

    if not candidate_hhmms:
        return {
            "order_status": "WINDOW_EXPIRED",
            "pricing_basis": "minute_sim" if is_m1_day_complete(m1_bars) else "insufficient_evidence",
            "reason": f"生效时间 {effective_start_ts} 超出可执行连续竞价窗口(截至 {exec_end_ts})",
        }

    last_block_status = "NO_VOLUME"
    last_block_reason = "执行窗口内无合格成交分钟"

    for h in candidate_hhmms:
        b = by_hhmm[h]
        op, hi, lo, cl, vol = float(b[1]), float(b[2]), float(b[3]), float(b[4]), int(b[5])
        if vol <= 0:
            last_block_status = "NO_VOLUME"
            last_block_reason = f"{hhmm_to_time_bj(h)} 分钟成交量为0"
            continue
        if int(order_shares) > 0 and vol < req_lots:
            last_block_status = "INSUFFICIENT_BAR_VOLUME"
            last_block_reason = f"{hhmm_to_time_bj(h)} 分钟成交量{vol}手小于整单{req_lots}手"
            continue

        if side_u == "BUY":
            if limit_up > 0 and op >= limit_up - 1e-6 and lo >= limit_up - 1e-6:
                last_block_status = "LIMIT_UP_LOCKED"
                last_block_reason = f"{hhmm_to_time_bj(h)} 封死涨停({limit_up:.2f})无法买入"
                continue
            exec_px = round_half_up(op * (1.0 + slip), 2)
            if limit_up > 0:
                exec_px = min(exec_px, limit_up)
            if limit_down > 0:
                exec_px = max(exec_px, limit_down)
            if max_buy_price > 0 and exec_px > max_buy_price + 1e-6:
                last_block_status = "ABOVE_MAX_BUY"
                last_block_reason = f"{hhmm_to_time_bj(h)} 含滑点买价{exec_px:.2f}超过追高上限{max_buy_price:.2f}"
                continue
            return {
                "order_status": "FILLED",
                "pricing_basis": "minute_sim",
                "exec_hhmm": h,
                "exec_time_bj": "09:25:00" if h == "0930" else hhmm_to_time_bj(h),
                "raw_price": op,
                "exec_price": exec_px,
                "bar_vol_lots": vol,
                "reason": "",
            }
        else:
            if limit_down > 0 and op <= limit_down + 1e-6 and hi <= limit_down + 1e-6:
                last_block_status = "LIMIT_DOWN_LOCKED"
                last_block_reason = f"{hhmm_to_time_bj(h)} 封死跌停({limit_down:.2f})无法卖出"
                continue
            exec_px = round_half_up(op * (1.0 - slip), 2)
            if limit_down > 0:
                exec_px = max(exec_px, limit_down)
            if limit_up > 0:
                exec_px = min(exec_px, limit_up)
            return {
                "order_status": "FILLED",
                "pricing_basis": "minute_sim",
                "exec_hhmm": h,
                "exec_time_bj": "09:25:00" if h == "0930" else hhmm_to_time_bj(h),
                "raw_price": op,
                "exec_price": exec_px,
                "bar_vol_lots": vol,
                "reason": "",
            }

    return {
        "order_status": last_block_status,
        "pricing_basis": "minute_sim" if is_m1_day_complete(m1_bars) else "insufficient_evidence",
        "reason": last_block_reason,
    }


def simulate_position_day_m1(
    m1_bars: Sequence[Sequence[Any]] | None,
    *,
    stop_loss: float,
    take_profit: float,
    sellable_shares: int,
    pending_sell_rollover: bool,
    sell_orders: Sequence[Mapping[str, Any]] = (),
    limit_down: float = 0.0,
    limit_up: float = 0.0,
    slip: float = 0.001,
    trailing_stage: str = "initial",
    rollover_reason: str = "",
) -> dict[str, Any]:
    """Chronologically simulate an existing holding across full-day 1-min OHLCV bars.

    Enforces:
      - Requires complete 0930 + 237 continuous bars (0931..1130, 1301..1457); otherwise returns insufficient_evidence.
      - 0930 (09:15-09:25 opening call auction): ONLY pre-submitted pending_sell_rollover may execute here.
        Stop-loss/take-profit observed at open execute on 0931 continuous bar (NEVER backfilled into 0930).
      - Continuous bars 0931..1130 and 1301..1457 (INCLUDING 1457): conservative same-bar priority
        stop_loss > take_profit > active sell_orders; same-bar SL+TP dual hit sets path_ambiguous=True.
      - System stop/TP cancels/shrinks conflicting active sell_orders so total sold <= sellable_shares.
      - 1458/1459/1500 closing call auction NEVER triggers continuous-auction fills even if vol > 0.
    """
    if not is_m1_day_complete(m1_bars):
        present = {str(b[0]) for b in (m1_bars or []) if len(b) >= 6}
        missing_cont = [h for h in CONTINUOUS_M1_HHMMS if h not in present]
        return {
            "pricing_basis": "insufficient_evidence",
            "fills": [],
            "cancelled_sell_order_ids": [],
            "remaining_sellable_shares": int(sellable_shares),
            "pending_sell_rollover_next": bool(pending_sell_rollover),
            "rollover_reason_next": rollover_reason,
            "missing_continuous_count": len(missing_cont),
        }

    by_hhmm = {str(b[0]): b for b in (m1_bars or []) if len(b) >= 6}
    rem_sellable = int(sellable_shares)
    fills: list[dict[str, Any]] = []
    cancelled_orders: list[str] = []
    rollover_next = False
    rollover_why_next = ""

    # Prepare active sell orders sorted deterministically by (start_hhmm, order_id)
    active_orders: list[dict[str, Any]] = []
    for idx, o in enumerate(sell_orders or []):
        start_h = first_eligible_continuous_hhmm(str(o.get("effective_start_ts") or o.get("signal_time_bj") or "13:00:00"))
        end_h = _last_eligible_continuous_hhmm(str(o.get("exec_end_ts") or "14:57:00"))
        if start_h is None or start_h > end_h:
            continue
        oid = str(o.get("order_id") or f"SELL_ORD_{idx + 1}")
        raw_sh = o.get("shares")
        req_sh = int(raw_sh) if raw_sh is not None else rem_sellable
        if req_sh <= 0:
            continue
        active_orders.append(
            {
                "order_id": oid,
                "source_slot": str(o.get("source_slot") or "close_decision"),
                "start_hhmm": start_h,
                "end_hhmm": end_h,
                "remaining_shares": req_sh,
                "reason": str(o.get("reason") or "盘中信号卖出"),
                "fill_count": 0,
            }
        )
    active_orders.sort(key=lambda x: (x["start_hhmm"], x["order_id"]))

    if rem_sellable <= 0:
        return {
            "pricing_basis": "minute_sim",
            "fills": [],
            "cancelled_sell_order_ids": [o["order_id"] for o in active_orders],
            "remaining_sellable_shares": 0,
            "pending_sell_rollover_next": False,
            "rollover_reason_next": "",
            "missing_continuous_count": 0,
        }

    def _clamp_sell(raw_px: float) -> float:
        px = round_half_up(raw_px * (1.0 - slip), 2)
        if limit_down > 0:
            px = max(px, limit_down)
        if limit_up > 0:
            px = min(px, limit_up)
        return px

    # Phase 1: 09:15-09:25 Opening Call Auction (0930 bar) — ONLY pre-submitted pending_sell_rollover!
    if pending_sell_rollover and rem_sellable > 0:
        b0 = by_hhmm["0930"]
        op0, hi0, vol0 = float(b0[1]), float(b0[2]), int(b0[5])
        req_lots = max(1, (rem_sellable + 99) // 100)
        locked_ld0 = limit_down > 0 and op0 <= limit_down + 1e-6 and hi0 <= limit_down + 1e-6
        if not locked_ld0 and vol0 >= req_lots:
            fills.append(
                {
                    "order_id": "ROLLOVER_OPEN",
                    "fill_index": 1,
                    "exec_hhmm": "0930",
                    "exec_time_bj": "09:25:00",
                    "raw_price": op0,
                    "exec_price": _clamp_sell(op0),
                    "shares": rem_sellable,
                    "trigger_source": "rollover_sell",
                    "reason": rollover_reason or "前日顺延开盘集合竞价卖出",
                    "path_ambiguous": False,
                    "pricing_basis": "minute_sim",
                }
            )
            rem_sellable = 0
            cancelled_orders.extend(o["order_id"] for o in active_orders if o["remaining_shares"] > 0)
            active_orders = []
        else:
            rollover_next = True
            rollover_why_next = rollover_reason or "开盘集合竞价跌停或量不足未能卖出"

    # Phase 2: Continuous Auction 0931..1130 & 1301..1457 (INCLUDING 1457; NEVER 1458/1459/1500!)
    if rem_sellable > 0:
        for h in CONTINUOUS_M1_HHMMS:
            if rem_sellable <= 0:
                break
            b = by_hhmm[h]
            op, hi, lo, cl, vol = float(b[1]), float(b[2]), float(b[3]), float(b[4]), int(b[5])
            locked_ld = limit_down > 0 and op <= limit_down + 1e-6 and hi <= limit_down + 1e-6
            if vol <= 0 or locked_ld:
                # If stop-loss or rollover was active while locked limit-down, keep rollover flag
                if (pending_sell_rollover or (stop_loss > 0 and lo <= stop_loss + 1e-6)) and locked_ld:
                    rollover_next = True
                    rollover_why_next = rollover_why_next or "盘中跌停封死卖不出顺延"
                continue

            # If rollover failed at 0930 OR an intraday stop-loss fired while locked at limit-down, retry immediately on unlock!
            if rollover_next and rem_sellable > 0:
                req_lots = max(1, (rem_sellable + 99) // 100)
                if vol >= req_lots:
                    fills.append(
                        {
                            "order_id": "ROLLOVER_CONT",
                            "fill_index": 1,
                            "exec_hhmm": h,
                            "exec_time_bj": hhmm_to_time_bj(h),
                            "raw_price": op,
                            "exec_price": _clamp_sell(op),
                            "shares": rem_sellable,
                            "trigger_source": "rollover_sell" if pending_sell_rollover else "stop_loss",
                            "reason": rollover_reason if pending_sell_rollover else (rollover_why_next or "跌停打开后顺延止损卖出"),
                            "path_ambiguous": False,
                            "pricing_basis": "minute_sim",
                        }
                    )
                    rem_sellable = 0
                    rollover_next = False
                    rollover_why_next = ""
                    cancelled_orders.extend(o["order_id"] for o in active_orders if o["remaining_shares"] > 0)
                    active_orders = []
                    break

            hit_sl = stop_loss > 0 and lo <= stop_loss + 1e-6
            hit_tp = take_profit > 0 and hi >= take_profit - 1e-6

            if hit_sl:
                req_lots = max(1, (rem_sellable + 99) // 100)
                if vol >= req_lots:
                    is_gap = h == "0931" and op <= stop_loss + 1e-6
                    raw_px = op if op <= stop_loss + 1e-6 else stop_loss
                    trig_src, base_why = classify_stop_exit(trailing_stage, is_gap_open=is_gap)
                    fills.append(
                        {
                            "order_id": f"SYS_{trig_src.upper()}_{h}",
                            "fill_index": 1,
                            "exec_hhmm": h,
                            "exec_time_bj": hhmm_to_time_bj(h),
                            "raw_price": raw_px,
                            "exec_price": _clamp_sell(raw_px),
                            "shares": rem_sellable,
                            "trigger_source": trig_src,
                            "reason": f"{base_why}({hhmm_to_time_bj(h)} 触发线{stop_loss:.2f})",
                            "path_ambiguous": bool(hit_sl and hit_tp),
                            "pricing_basis": "minute_sim",
                        }
                    )
                    rem_sellable = 0
                    cancelled_orders.extend(o["order_id"] for o in active_orders if o["remaining_shares"] > 0)
                    active_orders = []
                    break
            elif hit_tp:
                req_lots = max(1, (rem_sellable + 99) // 100)
                if vol >= req_lots:
                    raw_px = op if op >= take_profit - 1e-6 else take_profit
                    fills.append(
                        {
                            "order_id": f"SYS_TAKE_PROFIT_{h}",
                            "fill_index": 1,
                            "exec_hhmm": h,
                            "exec_time_bj": hhmm_to_time_bj(h),
                            "raw_price": raw_px,
                            "exec_price": _clamp_sell(raw_px),
                            "shares": rem_sellable,
                            "trigger_source": "take_profit",
                            "reason": f"盘中触及止盈价({hhmm_to_time_bj(h)} 触发线{take_profit:.2f})",
                            "path_ambiguous": False,
                            "pricing_basis": "minute_sim",
                        }
                    )
                    rem_sellable = 0
                    cancelled_orders.extend(o["order_id"] for o in active_orders if o["remaining_shares"] > 0)
                    active_orders = []
                    break

            # Active pending SELL orders eligible at this minute
            vol_left = vol
            for ord_obj in active_orders:
                if rem_sellable <= 0:
                    break
                if ord_obj["remaining_shares"] <= 0:
                    continue
                if not (ord_obj["start_hhmm"] <= h <= ord_obj["end_hhmm"]):
                    continue
                sh = min(ord_obj["remaining_shares"], rem_sellable)
                req_lots = max(1, (sh + 99) // 100)
                if vol_left < req_lots:
                    continue
                ord_obj["fill_count"] += 1
                ord_obj["remaining_shares"] -= sh
                rem_sellable -= sh
                vol_left -= req_lots
                fills.append(
                    {
                        "order_id": ord_obj["order_id"],
                        "fill_index": ord_obj["fill_count"],
                        "exec_hhmm": h,
                        "exec_time_bj": hhmm_to_time_bj(h),
                        "raw_price": op,
                        "exec_price": _clamp_sell(op),
                        "shares": sh,
                        "trigger_source": ord_obj["source_slot"],
                        "reason": ord_obj["reason"],
                        "path_ambiguous": False,
                        "pricing_basis": "minute_sim",
                    }
                )

    return {
        "pricing_basis": "minute_sim",
        "fills": fills,
        "cancelled_sell_order_ids": cancelled_orders,
        "remaining_sellable_shares": rem_sellable,
        "pending_sell_rollover_next": rollover_next,
        "rollover_reason_next": rollover_why_next,
        "missing_continuous_count": 0,
    }
