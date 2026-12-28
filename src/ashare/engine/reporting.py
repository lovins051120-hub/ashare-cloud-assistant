"""100% pure-Python trader-vernacular 6-slot mobile email templates & 1200-char priority trimmer."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any, Mapping

BANNED_AI_PHRASES: tuple[str, ...] = (
    "综上所述",
    "值得注意的是",
    "总体来看",
    "赋能",
    "生态闭环",
    "总而言之",
    "不难发现",
    "从宏观层面来看",
)

_DATE_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def assert_no_ai_cliches(text: str) -> None:
    """Guard against AI-style corporate/essay clichés in generated mobile reports."""
    found = [p for p in BANNED_AI_PHRASES if p in text]
    if found:
        raise ValueError(f"简报命中禁用AI腔词汇: {', '.join(found)}")


def _validate_snapshot_doc(data: Any, expected_date: str) -> tuple[bool, str]:
    """Validate snapshot JSON integrity (status=='ok', target_trade_date==dir date, data_time matches expected_date).

    Deliberate flat days (status=='ok' with empty candidates/buy_signals) are strictly valid!
    Error/partial/incomplete/date-mismatched snapshots are strictly rejected.
    """
    if not isinstance(data, dict) or not data:
        return False, ""
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    raw_status = str(data.get("status") or meta.get("status") or "").strip().lower()
    if raw_status:
        if raw_status != "ok":
            return False, ""
    else:
        # Legacy snapshot without explicit status: must carry real slot metadata (sentiment or market_regime or market_summary)
        if not any(isinstance(data.get(k), dict) for k in ("sentiment", "market_regime", "market_summary")):
            return False, ""
    td = str(data.get("target_trade_date") or meta.get("target_trade_date") or "").strip()[:10]
    if td != expected_date:
        return False, ""
    data_time = str(
        data.get("data_time")
        or meta.get("data_time")
        or data.get("run_time_bj")
        or meta.get("run_time_bj")
        or ""
    ).strip()
    if not data_time or data_time[:10] != expected_date:
        return False, ""
    ver = str(data.get("strategy_rule_version") or meta.get("strategy_rule_version") or "").strip()
    return True, ver


def check_verification_status(
    snapshots_dir: Path,
    target_date: str,
    *,
    min_verified_days: int = 180,
    min_verified_trading_snapshots: int = 120,
    unverified_tag: str = "【未验证】",
    current_strategy_rule_version: str = "",
) -> dict[str, Any]:
    """Verify forward snapshot history meets BOTH >=180 natural-day span AND >=120 valid trading snapshots.

    Validates date, status (error snapshots excluded; deliberate flat days included), data_time, and strategy_rule_version.
    """
    valid_dates: list[str] = []
    cur_ver_dates: list[str] = []
    version_counts: dict[str, int] = {}
    invalid_or_error_days = 0
    cur_ver = str(current_strategy_rule_version or "").strip()

    if snapshots_dir.exists():
        for child in sorted(snapshots_dir.iterdir()):
            if not child.is_dir() or not _DATE_DIR_RE.match(child.name):
                continue
            if child.name > target_date:
                continue
            saw_candidate_file = False
            has_valid = False
            matched_ver = ""
            for fname in ("close_decision.json", "afterhours.json"):
                fp = child / fname
                if not fp.exists():
                    continue
                saw_candidate_file = True
                try:
                    data = json.loads(fp.read_text(encoding="utf-8"))
                    ok, ver = _validate_snapshot_doc(data, child.name)
                    if ok:
                        has_valid = True
                        if ver:
                            matched_ver = ver
                        if not cur_ver or ver == cur_ver:
                            break
                except Exception:  # noqa: BLE001
                    continue
            if has_valid:
                valid_dates.append(child.name)
                if matched_ver:
                    version_counts[matched_ver] = version_counts.get(matched_ver, 0) + 1
                if cur_ver and matched_ver == cur_ver:
                    cur_ver_dates.append(child.name)
            elif saw_candidate_file:
                invalid_or_error_days += 1

    if not valid_dates:
        return {
            "verified": False,
            "tag": unverified_tag,
            "threshold_label": "未达到最低统计样本门槛",
            "earliest_date": "",
            "span_days": 0,
            "snapshot_days": 0,
            "invalid_or_error_days": invalid_or_error_days,
            "current_strategy_rule_version": cur_ver,
            "current_version_earliest_date": "",
            "current_version_span_days": 0,
            "current_version_snapshot_days": 0,
            "version_snapshot_counts": version_counts,
        }

    earliest = valid_dates[0]
    span_days = (date.fromisoformat(target_date) - date.fromisoformat(earliest)).days
    snapshot_days = len(valid_dates)
    cur_earliest = cur_ver_dates[0] if cur_ver_dates else ""
    cur_span_days = (date.fromisoformat(target_date) - date.fromisoformat(cur_earliest)).days if cur_earliest else 0
    cur_snap_days = len(cur_ver_dates)

    if cur_ver:
        verified = cur_span_days >= min_verified_days and cur_snap_days >= min_verified_trading_snapshots
    else:
        verified = span_days >= min_verified_days and snapshot_days >= min_verified_trading_snapshots
    return {
        "verified": verified,
        "tag": "" if verified else unverified_tag,
        "threshold_label": "达到最低统计样本门槛" if verified else "未达到最低统计样本门槛",
        "earliest_date": earliest,
        "span_days": span_days,
        "snapshot_days": snapshot_days,
        "invalid_or_error_days": invalid_or_error_days,
        "current_strategy_rule_version": cur_ver,
        "current_version_earliest_date": cur_earliest,
        "current_version_span_days": cur_span_days,
        "current_version_snapshot_days": cur_snap_days,
        "version_snapshot_counts": version_counts,
    }


def _join_blocks(blocks: list[str]) -> str:
    return "\n\n".join(b.strip() for b in blocks if b and b.strip())


def trim_sections_to_budget(
    protected_blocks: list[str],
    trimmable_sections: list[dict[str, Any]],
    *,
    max_chars: int = 1200,
) -> str:
    """Keep body <= max_chars by trimming low-priority sections first; NEVER trim protected_blocks.

    Trimming priority order (lowest priority trimmed first):
      1: watchlist details -> 2: news count -> 3: ETF details -> 4: board details
    """
    sections = [
        {
            "key": str(sec.get("key", "")),
            "priority": int(sec.get("priority", 1)),
            "header": str(sec.get("header", "")),
            "lines": list(sec.get("lines") or []),
            "compact": str(sec.get("compact", "")),
            "dropped": False,
            "use_compact": False,
        }
        for sec in trimmable_sections
    ]

    def _render_sec(s: dict[str, Any]) -> str:
        if s["dropped"]:
            return ""
        if s["use_compact"]:
            return s["compact"].strip()
        if not s["lines"]:
            return ""
        body_lines = ([s["header"]] if s["header"] else []) + s["lines"]
        return "\n".join(body_lines)

    def _assemble() -> str:
        blocks = list(protected_blocks)
        for s in sections:
            txt = _render_sec(s)
            if txt:
                blocks.append(txt)
        return _join_blocks(blocks)

    text = _assemble()
    if len(text) <= max_chars:
        return text

    # Trim strictly in ascending priority order: 1 (watchlist) -> 2 (news) -> 3 (etf) -> 4 (boards)
    for sec in sorted(sections, key=lambda x: x["priority"]):
        while len(text) > max_chars and not sec["use_compact"] and len(sec["lines"]) > 1:
            sec["lines"].pop()
            text = _assemble()
        if len(text) <= max_chars:
            break
        if sec["compact"] and not sec["use_compact"]:
            sec["use_compact"] = True
            text = _assemble()
        if len(text) <= max_chars:
            break
        sec["dropped"] = True
        text = _assemble()
        if len(text) <= max_chars:
            break

    return text


def _fmt_pct(val: float | None) -> str:
    if val is None:
        return "--"
    return f"{'+' if val >= 0 else ''}{val:.2f}%"


def _build_etf_section(etf_panel: Mapping[str, Any] | None) -> dict[str, Any]:
    if not etf_panel or not etf_panel.get("ok") or not etf_panel.get("items"):
        return {
            "key": "etf",
            "priority": 3,
            "header": "【科创ETF参考（独立小栏，不顶替个股）】",
            "lines": ["- 科创ETF行情暂缺"],
            "compact": "【科创ETF参考】暂缺",
        }
    lines = []
    short_parts = []
    for it in etf_panel["items"][:4]:
        line = f"- {it['name']}({it['code']}) {it['price']:.3f} ({_fmt_pct(it['pct_chg'])}) 额{it['amount_yi']:.1f}亿"
        lines.append(line)
        short_parts.append(f"{it['code']}{_fmt_pct(it['pct_chg'])}")
    return {
        "key": "etf",
        "priority": 3,
        "header": "【科创ETF参考（独立小栏，不顶替个股）】",
        "lines": lines,
        "compact": "【科创ETF参考】" + " / ".join(short_parts),
    }


def _build_news_section(top_news: list[dict[str, Any]], *, max_items: int = 6) -> dict[str, Any]:
    if not top_news:
        return {
            "key": "news",
            "priority": 2,
            "header": "【核心快讯】",
            "lines": ["- 暂无重点新增快讯"],
            "compact": "",
        }
    # Prefer major-tagged news first while preserving recency
    ordered = sorted(top_news, key=lambda x: (0 if x.get("is_major") else 1))[:max_items]
    lines = []
    for n in ordered:
        t_str = str(n.get("time_bj", ""))[11:16]
        prefix = f"[{t_str}] " if t_str else ""
        lines.append(f"- {prefix}{str(n.get('title', '')).strip()[:44]}")
    compact = f"【核心快讯】{lines[0][2:]}" if lines else ""
    return {
        "key": "news",
        "priority": 2,
        "header": "【核心快讯】",
        "lines": lines,
        "compact": compact,
    }


def _build_boards_section(
    drilled_boards: list[dict[str, Any]],
    retreat_boards: list[dict[str, Any]],
) -> dict[str, Any]:
    if not drilled_boards:
        return {
            "key": "boards",
            "priority": 4,
            "header": "【热门板块】",
            "lines": ["- 今日暂无达标强势板块"],
            "compact": "【热门板块】暂无强势主线",
        }
    lines = []
    compact_parts = []
    for b in drilled_boards[:4]:
        line = (
            f"- {b['board_name']}({b['stage']}) {_fmt_pct(b['pct_chg'])} "
            f"超额{_fmt_pct(b['excess_pct'])} 涨停{b['limit_up_count']}家 "
            f"量比{b['turnover_ratio_5d']:.2f} 连榜{b['consecutive_days']}天 强{b['strength_score']:.0f}"
        )
        lines.append(line)
        compact_parts.append(f"{b['board_name']}({b['stage']}{_fmt_pct(b['pct_chg'])})")
    if retreat_boards:
        names = "、".join(b["board_name"] for b in retreat_boards[:3])
        lines.append(f"- 退潮避坑：{names}")
    return {
        "key": "boards",
        "priority": 4,
        "header": "【热门板块】",
        "lines": lines,
        "compact": "【热门板块】" + "；".join(compact_parts[:3]),
    }


def _build_watchlist_section(watchlist: list[dict[str, Any]]) -> dict[str, Any]:
    if not watchlist:
        return {
            "key": "watchlist",
            "priority": 1,
            "header": "【观察股票】",
            "lines": ["- 暂无符合基础门槛的主板观察股"],
            "compact": "【观察股票】暂无达标主板股",
        }
    lines = []
    short_codes = []
    for w in watchlist[:5]:
        missing = "；".join(w.get("missing_conditions") or ["继续观察量价配合"])
        lines.append(
            f"- {w['name']}({w['code']}) {w['price']:.2f}({_fmt_pct(w.get('pct_chg'))}) "
            f"[{w.get('board_name', '')}] 得分{w.get('score', 0):.0f}｜差：{missing}"
        )
        short_codes.append(f"{w['name']}({w['code']})")
    return {
        "key": "watchlist",
        "priority": 1,
        "header": "【观察股票（未买及还差什么条件）】",
        "lines": lines,
        "compact": "【观察股票】" + "、".join(short_codes[:3]),
    }


def _format_buy_signals_block(buy_signals: list[dict[str, Any]]) -> str:
    if not buy_signals:
        return ""
    lines = ["【尾盘买入建议（6要素条件单）】"]
    for idx, sig in enumerate(buy_signals, 1):
        tp_v = float(sig.get("take_profit") or 0.0)
        tp_line = (
            f"   止损价：{sig['stop_loss']:.2f}｜止盈价：{tp_v:.2f}"
            if tp_v > 0
            else f"   止损价：{sig['stop_loss']:.2f}｜移动止盈：涨6%抬保本，涨10%回撤7%止盈，破10日线走"
        )
        lines.extend(
            [
                f"{idx}. {sig['name']}({sig['code']})｜{sig['board_name']}｜得分{sig['score']:.0f}",
                f"   股数：{sig['shares']}股｜参考价：{sig['ref_price']:.2f}｜追高上限：{sig['max_buy_price']:.2f}",
                tp_line,
                f"   放弃条件：{sig['abandon_rule']}",
                f"   理由：{sig['reason']}",
            ]
        )
    return "\n".join(lines)


def _format_sell_signals_block(
    sell_signals: list[dict[str, Any]],
    intraday_triggered: list[dict[str, Any]],
) -> str:
    lines: list[str] = []
    if sell_signals:
        lines.append("【持仓卖出指令】")
        for sig in sell_signals:
            lines.append(
                f"- {sig.get('action_label', '卖出')} {sig['name']}({sig['code']}) "
                f"{sig['shares']}股 参考价{sig['ref_price']:.2f}｜原因：{sig['reason']}"
            )
    if intraday_triggered:
        lines.append("【盘中条件单提醒】")
        for tr in intraday_triggered:
            lines.append(f"- {tr['name']}({tr['code']})：{tr['note']}")
    return "\n".join(lines)


def _format_account_line(acct: Mapping[str, Any] | None) -> str:
    if not acct:
        return "模拟账：尚未建账"
    nav = float(acct.get("unit_nav", 1.0))
    dd = float(acct.get("current_drawdown_pct", 0.0)) * 100.0
    cash = float(acct.get("cash", 0.0))
    pos_cnt = len(acct.get("positions") or [])
    paused = "｜【已熔断停买】" if acct.get("buy_paused") else ""
    return f"模拟账：净值{nav:.3f} 回撤{dd:.1f}% 持仓{pos_cnt}只 可用现金{cash:.0f}元{paused}"


def _build_close_decision_subject(
    *,
    buy_signals: list[dict[str, Any]],
    sell_signals: list[dict[str, Any]],
    sentiment_score: float | None,
    delayed_tag: str = "",
) -> str:
    s_txt = f"大盘情绪{sentiment_score:.0f}" if sentiment_score is not None else "大盘情绪--"
    n_buy = len(buy_signals)
    n_sell = len(sell_signals)
    if n_sell > 0 and n_buy > 0:
        action = f"卖{n_sell}买{n_buy}"
    elif n_buy == 1:
        action = f"买1只({buy_signals[0]['code']})"
    elif n_buy > 1:
        action = f"买{n_buy}只"
    elif n_sell == 1:
        lbl = sell_signals[0].get("action_label") or "卖"
        action = f"{lbl}{sell_signals[0]['code']}"
    elif n_sell > 1:
        action = f"卖{n_sell}只"
    else:
        action = "不买"
    prefix = f"14:30{delayed_tag}"
    return f"{prefix} {action}｜{s_txt}"


def render_slot_report(
    slot: str,
    payload: Mapping[str, Any],
    *,
    max_body_chars: int = 1200,
) -> tuple[str, str]:
    """Render concise plain-text (subject, body) for any of the 6 Beijing-time slots."""
    data_time = str(payload.get("data_time") or "")
    target_date = str(payload.get("target_trade_date") or "")
    ver_tag = str(payload.get("unverified_tag") or "")
    acct = payload.get("account_snapshot") or {}
    etf_panel = payload.get("etf_panel")
    top_news = list(payload.get("top_news") or [])
    drilled_boards = list(payload.get("drilled_boards") or [])
    retreat_boards = list(payload.get("retreat_boards") or [])
    indices = payload.get("indices") or {}
    sh_idx = indices.get("000001") or {}
    renewal_warn = str(payload.get("calendar_renewal_warning") or "")
    delayed = bool(payload.get("delayed", False))

    protected: list[str] = []
    trimmable: list[dict[str, Any]] = []

    if slot == "premarket":
        d_tag = "(延迟)" if delayed else ""
        subject = f"08:30 盘前{d_tag}｜隔夜要闻与持仓复核"
        header_lines = [
            f"结论：盘前看隔夜消息和持仓防守线，开盘前不盲目挂追高单。{ver_tag}",
            f"数据时间：{data_time}（上日上证{_fmt_pct(sh_idx.get('pct_chg'))}）",
            _format_account_line(acct),
        ]
        if renewal_warn:
            header_lines.append(f"提醒：{renewal_warn}")
        pos_lines = []
        for p in acct.get("positions") or []:
            tp_val = float(p.get("take_profit") or 0.0)
            peak_val = float(p.get("peak_price") or p.get("last_close") or p.get("avg_cost") or 0.0)
            tp_part = f"止盈{tp_val:.2f}" if tp_val > 0 else f"移动止盈(最高{peak_val:.2f})"
            pos_lines.append(
                f"- 持仓 {p['name']}({p['code']}) {p['shares']}股 成本{p['avg_cost']:.2f} "
                f"止损{p['stop_loss']:.2f} {tp_part}"
            )
        if pos_lines:
            header_lines.extend(["", "【当前持仓与条件单线】"] + pos_lines)
        else:
            header_lines.append("持仓：目前空仓，盯紧竞价和最强板块启动。")
        protected.append("\n".join(header_lines))
        trimmable.extend([_build_news_section(top_news, max_items=6), _build_etf_section(etf_panel)])

    elif slot == "auction":
        sh_pct_txt = _fmt_pct(sh_idx.get("pct_chg"))
        now_hhmm = str(payload.get("run_time_bj") or "09:26")[11:16] or "09:26"
        if delayed:
            subject = f"{now_hhmm} 开盘初段快报(竞价延迟)｜上证{sh_pct_txt}"
        else:
            subject = f"09:26 竞价｜上证{sh_pct_txt} 关注前排封单"
        open_desc = "高开" if (sh_idx.get("pct_chg") or 0) > 0.1 else ("低开" if (sh_idx.get("pct_chg") or 0) < -0.1 else "平开")
        header_lines = [
            f"结论：上证竞价{open_desc}({sh_pct_txt})，早盘前15分钟分歧大，只看不追高。{ver_tag}",
            f"数据时间：{data_time}",
            _format_account_line(acct),
        ]
        auction_leaders = list(payload.get("auction_leaders") or [])
        if auction_leaders:
            header_lines.append("")
            header_lines.append("【前排竞价与封单】")
            for q in auction_leaders[:5]:
                seal_yi = float(q.get("bid1_amount_yuan", 0.0)) / 1e8
                header_lines.append(
                    f"- {q['name']}({q['code']}) 开{q['open']:.2f}({_fmt_pct(q.get('pct_chg'))}) 买一封单{seal_yi:.2f}亿"
                )
        protected.append("\n".join(header_lines))
        trimmable.extend([_build_news_section(top_news, max_items=4), _build_etf_section(etf_panel)])

    elif slot == "midday":
        sent = payload.get("sentiment") or {}
        s_score = sent.get("score")
        s_label = sent.get("label", "")
        metrics = sent.get("metrics") or {}
        signals = payload.get("signals") or {}
        buy_signals = list(signals.get("buy_signals") or [])
        sell_signals = list(signals.get("sell_signals") or [])
        intraday_triggered = list(signals.get("intraday_triggered") or [])
        watchlist = list(signals.get("watchlist") or payload.get("watchlist") or [])
        blocked_reasons = list(signals.get("buy_blocked_reasons") or [])
        d_tag = "(超时禁买)" if signals.get("buy_cutoff_hit") else ("(延迟)" if delayed else "")
        s_txt = f"{s_score:.0f}" if s_score is not None else "--"
        if sell_signals and buy_signals:
            subject = f"11:35{d_tag} 午盘卖{len(sell_signals)}买{len(buy_signals)}｜大盘情绪{s_txt}"
        elif buy_signals:
            subject = f"11:35{d_tag} 午盘买{len(buy_signals)}只｜大盘情绪{s_txt}"
        elif sell_signals:
            subject = f"11:35{d_tag} 午盘卖{len(sell_signals)}只｜大盘情绪{s_txt}"
        else:
            subject = f"11:35{d_tag} 午盘不买｜大盘情绪{s_txt}"

        if buy_signals:
            headline = f"结论：午盘防骗炮达标买{len(buy_signals)}只，13:00午后开盘按条件单挂单，不达条件别硬追。{ver_tag}"
        else:
            why = "；".join(blocked_reasons[:2]) if blocked_reasons else "早盘盘面或微结构未达严门槛"
            headline = f"结论：午盘不买（{why}），留到14:30尾盘再确认。{ver_tag}"
        header_lines = [
            headline,
            f"大盘情绪：{s_txt}分（{s_label}）｜涨{metrics.get('up_count', 0)}/跌{metrics.get('down_count', 0)} "
            f"涨停{metrics.get('zt_count', 0)} 跌停{metrics.get('dt_count', 0)} 炸板{metrics.get('zb_count', '--')}",
            f"量能预估：全天约{metrics.get('est_full_day_turnover_yi', 0):.0f}亿（较20日均{metrics.get('vol_ratio_20d', '--')}倍）｜时间：{data_time}",
            _format_account_line(acct),
        ]
        protected.append("\n".join(header_lines))
        sell_block = _format_sell_signals_block(sell_signals, intraday_triggered)
        if sell_block:
            protected.append(sell_block)
        buy_block = _format_buy_signals_block(buy_signals)
        if buy_block:
            protected.append(buy_block)
        trimmable.extend(
            [
                _build_watchlist_section(watchlist),
                _build_boards_section(drilled_boards, retreat_boards),
                _build_etf_section(etf_panel),
            ]
        )

    elif slot == "close_decision":
        sent = payload.get("sentiment") or {}
        s_score = sent.get("score")
        s_label = sent.get("label", "")
        metrics = sent.get("metrics") or {}
        signals = payload.get("signals") or {}
        buy_signals = list(signals.get("buy_signals") or [])
        sell_signals = list(signals.get("sell_signals") or [])
        intraday_triggered = list(signals.get("intraday_triggered") or [])
        watchlist = list(signals.get("watchlist") or [])
        blocked_reasons = list(signals.get("buy_blocked_reasons") or [])
        d_tag = "(超时禁买)" if signals.get("buy_cutoff_hit") else ""

        subject = _build_close_decision_subject(
            buy_signals=buy_signals,
            sell_signals=sell_signals,
            sentiment_score=s_score,
            delayed_tag=d_tag,
        )
        if buy_signals:
            headline = f"结论：尾盘计划买{len(buy_signals)}只，按下面条件单参数挂单，不达条件别硬追。{ver_tag}"
        else:
            why = "；".join(blocked_reasons[:2]) if blocked_reasons else "候选股未同时满足分数与空间要求"
            headline = f"结论：今天不买（{why}），管住手先观望。{ver_tag}"

        header_lines = [
            headline,
            f"大盘情绪：{s_score:.0f}分（{s_label}）｜涨{metrics.get('up_count', 0)}/跌{metrics.get('down_count', 0)} "
            f"涨停{metrics.get('zt_count', 0)} 跌停{metrics.get('dt_count', 0)} 炸板{metrics.get('zb_count', '--')} "
            f"连板高{metrics.get('max_lbc', 0)}",
            f"量能预估：全天约{metrics.get('est_full_day_turnover_yi', 0):.0f}亿（20日比{metrics.get('vol_ratio_20d', '--')}倍）｜时间：{data_time}",
            _format_account_line(acct),
        ]
        if renewal_warn:
            header_lines.append(f"提醒：{renewal_warn}")
        protected.append("\n".join(header_lines))

        sell_block = _format_sell_signals_block(sell_signals, intraday_triggered)
        if sell_block:
            protected.append(sell_block)
        buy_block = _format_buy_signals_block(buy_signals)
        if buy_block:
            protected.append(buy_block)

        trimmable.extend(
            [
                _build_watchlist_section(watchlist),
                _build_news_section(top_news, max_items=4),
                _build_etf_section(etf_panel),
                _build_boards_section(drilled_boards, retreat_boards),
            ]
        )

    elif slot == "afterhours":
        bench_name = str(payload.get("benchmark_name") or "上证")
        nav = float(acct.get("unit_nav", 1.0))
        excess_pct = float(payload.get("excess_return_pct", 0.0))
        beat_txt = f"跑赢{bench_name}{_fmt_pct(excess_pct)}" if excess_pct >= 0 else f"跑输{bench_name}{_fmt_pct(excess_pct)}"
        subject = f"20:30 总结｜净值{nav:.3f} {beat_txt}"

        sent = payload.get("sentiment") or {}
        s_score = sent.get("score")
        metrics = sent.get("metrics") or {}
        trades_today = list(payload.get("trades_today") or [])
        header_lines = [
            f"结论：日终模拟账已结算，当前净值{nav:.3f}（{beat_txt}）。{ver_tag}",
            f"收盘情绪：{s_score:.0f}分（{sent.get('label', '')}）｜成交{metrics.get('sh_sz_turnover_yi', 0):.0f}亿 "
            f"涨停{metrics.get('zt_count', 0)} 跌停{metrics.get('dt_count', 0)} 炸板{metrics.get('zb_count', '--')}",
            _format_account_line(acct) + f"｜数据时间：{data_time}",
        ]
        if renewal_warn:
            header_lines.append(f"提醒：{renewal_warn}")
        if excess_pct < 0:
            header_lines.append(f"基准预警：当前累计收益跑输{bench_name}（{excess_pct:.2f}%），注意控制出手频率。")
        if trades_today:
            header_lines.append("")
            header_lines.append("【今日模拟成交】")
            for tr in trades_today:
                header_lines.append(
                    f"- {tr['side']} {tr['name']}({tr['code']}) {tr['shares']}股 成交{tr['exec_price']:.2f} "
                    f"净额{tr['net_amount']:.0f}元（{tr.get('reason', '')}）"
                )
        protected.append("\n".join(header_lines))
        trimmable.extend(
            [
                _build_news_section(top_news, max_items=6),
                _build_etf_section(etf_panel),
                _build_boards_section(drilled_boards, retreat_boards),
            ]
        )

    elif slot == "weekend":
        subject = f"周日要闻｜下周重点关注方向（下个交易日{target_date}）"
        header_lines = [
            f"结论：周末梳理重磅消息，下个交易日（{target_date}）盘前看竞价承接，不盲目追高。{ver_tag}",
            f"整理时间：{data_time}",
            _format_account_line(acct),
        ]
        if renewal_warn:
            header_lines.append(f"提醒：{renewal_warn}")
        protected.append("\n".join(header_lines))
        trimmable.append(_build_news_section(top_news, max_items=6))

    else:
        raise ValueError(f"未知渲染槽位: {slot}")

    body = trim_sections_to_budget(protected, trimmable, max_chars=max_body_chars)
    assert_no_ai_cliches(subject + "\n" + body)
    return subject, body


def _strip_nested_parens(text: str) -> str:
    """Flatten nested parenthetical hints like '冰点退潮（空仓观望）' into '冰点退潮·空仓观望'."""
    s = str(text or "").strip()
    if not s:
        return ""
    s = s.replace("（", "·").replace("）", "").replace("(", "·").replace(")", "")
    return re.sub(r"·{2,}", "·", s).strip("·")


def build_afterhours_next_day_plan(
    payload: Mapping[str, Any],
    settings_cfg: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build deterministic next-trading-day checklist & plain-trader watch plan for 20:30 summary."""
    strat = (settings_cfg or {}).get("strategy") or {}
    mid_cfg = strat.get("midday") or {}
    sent_min = int(round(float(strat.get("sentiment_buy_min", 45))))
    sent_max = int(round(float(strat.get("sentiment_buy_max", 82))))
    mid_min = int(round(float(mid_cfg.get("sentiment_buy_min", 58))))
    attack_min = int(strat.get("market_regime_attack_min_above", 2))

    regime = payload.get("market_regime") or {}
    has_regime = bool(regime.get("regime"))
    above_cnt = int(regime.get("above_count") or 0)
    total_cnt = int(regime.get("total_count") or 4)
    regime_ok = regime.get("regime") == "attack"

    sent = payload.get("sentiment") or {}
    score = sent.get("score")
    score_val = float(score) if score is not None else None
    sent_ok = score_val is not None and (sent_min <= score_val <= sent_max)
    metrics = sent.get("metrics") or {}
    zb_rate = metrics.get("zb_rate_pct")
    vol_ratio = metrics.get("vol_ratio_20d")
    dt_cnt = int(metrics.get("dt_count") or 0)
    zt_cnt = int(metrics.get("zt_count") or 0)

    boards = list(payload.get("drilled_boards") or [])
    retreats = list(payload.get("retreat_boards") or [])
    cands = [c for c in (payload.get("candidates") or []) if c.get("qualifies_public_rules")]
    news_sum = payload.get("news_summary") or {}

    checks: list[dict[str, Any]] = []
    if has_regime:
        req_above = int(regime.get("required_above") or attack_min)
        deep_bear = bool(regime.get("deep_bear_active"))
        gap = max(0, req_above - above_cnt)
        if regime_ok:
            detail_txt = (
                f"深熊达标：{above_cnt}/{total_cnt}核心指数站上20日线（≥{req_above}/{total_cnt}），进入进攻期"
                if deep_bear
                else f"{above_cnt}/{total_cnt}核心指数站上20日线，已处进攻期"
            )
        elif deep_bear:
            detail_txt = f"深熊强化（全线低于60日线）：{above_cnt}/{total_cnt}站上20日线，需满{req_above}/{total_cnt}（还差{gap}个）才重启开仓"
        else:
            detail_txt = f"{above_cnt}/{total_cnt}站上20日线，还差{gap}个指数回归进攻期"
        checks.append(
            {
                "key": "regime",
                "label": "趋势大门",
                "passed": regime_ok,
                "detail": detail_txt,
            }
        )
    else:
        checks.append(
            {
                "key": "regime",
                "label": "趋势大门",
                "passed": False,
                "detail": f"需至少{attack_min}/4核心指数站上20日线",
            }
        )

    if score_val is None:
        sent_detail = f"开仓区间 {sent_min}–{sent_max} 分，待盘中实时确认"
    elif score_val < sent_min:
        sent_detail = f"当前 {score_val:.0f} 分，距尾盘线 {sent_min} 分差 {sent_min - score_val:.0f} 分，距午盘线 {mid_min} 分差 {mid_min - score_val:.0f} 分"
    elif score_val > sent_max:
        sent_detail = f"当前 {score_val:.0f} 分已高于过热线 {sent_max} 分，防高位分歧回落"
    else:
        sent_detail = f"当前 {score_val:.0f} 分位于 {sent_min}–{sent_max} 可开仓区间"
    checks.append({"key": "sentiment", "label": "情绪大门", "passed": sent_ok, "detail": sent_detail})

    eco_ok = (zb_rate is None or float(zb_rate) <= 35.0) and (dt_cnt <= max(zt_cnt, 15))
    eco_parts = [f"涨停{zt_cnt}/跌停{dt_cnt}"]
    if zb_rate is not None:
        eco_parts.append(f"炸板率{float(zb_rate):.1f}%")
    if vol_ratio is not None:
        eco_parts.append(f"量能{float(vol_ratio):.2f}倍")
    checks.append(
        {
            "key": "ecology",
            "label": "封板与量能",
            "passed": eco_ok,
            "detail": " · ".join(eco_parts),
        }
    )

    if (not has_regime or regime_ok) and sent_ok and cands:
        stance = "顺势择强，盯紧前排承接"
    elif score_val is not None and score_val > sent_max:
        stance = "情绪偏热，只看不追高防分歧"
    elif (has_regime and not regime_ok) or (score_val is not None and score_val < 30):
        stance = "守住空仓防线，等放量企稳信号"
    else:
        stance = "控制出手节奏，盘中看强弱再定"

    watch_points: list[str] = []
    if dt_cnt > zt_cnt:
        watch_points.append(f"09:26 竞价先看跌停家数能否从今日 {dt_cnt} 家大幅收敛，跌停不减不抄底。")
    elif boards:
        top_names = "、".join(str(b.get("board_name") or "") for b in boards[:2] if b.get("board_name"))
        watch_points.append(f"09:26 竞价盯紧今日领涨方向 {top_names} 的前排封单与高开承接。")
    else:
        watch_points.append("09:26 竞价先看核心指数开盘强弱与主板前排资金承接，早盘不盲目追高。")

    if cands:
        watch_points.append(f"11:35 午盘与 14:30 尾盘重点跟踪 {len(cands)} 只达标观察主板股，按条件单执行。")
    elif score_val is not None and score_val < sent_min:
        watch_points.append(f"11:35 / 14:30 需情绪回暖至 {sent_min} 分以上且放量才考虑新开仓，达不到继续空仓。")
    else:
        watch_points.append("11:35 午盘严门槛防骗炮，14:30 尾盘再结合全天量能与板块持续性确认出手。")

    bull_secs = list(news_sum.get("bullish_sectors") or [])
    bear_secs = list(news_sum.get("bearish_sectors") or [])
    if retreats:
        ret_names = "、".join(str(b.get("board_name") or "") for b in retreats[:2] if b.get("board_name"))
        watch_points.append(f"风控避坑：远离退潮板块 {ret_names}，有老仓严格按券商止损/10日线纪律执行。")
    elif bull_secs:
        watch_points.append(f"消息面催化集中在 {'、'.join(bull_secs[:2])}，明早观察资金是否兑现而非高开砸盘。")
    elif bear_secs:
        watch_points.append(f"消息面提示 {'、'.join(bear_secs[:2])} 承压，回避相关弱势票并盯紧持仓防守线。")
    else:
        watch_points.append("持仓股以券商条件单止损/移动止盈为准，不盘中情绪化临时改规则。")

    plan_text = stance + "\n" + "\n".join(watch_points) + "\n" + "\n".join(c["detail"] for c in checks)
    assert_no_ai_cliches(plan_text)
    return {
        "stance": stance,
        "checks": checks,
        "watch_points": watch_points[:3],
    }


def build_slot_summary_card(slot: str, payload: Mapping[str, Any]) -> dict[str, str]:
    """Build concise plain-trader-vernacular title/headline/subline for public mobile PWA cards."""
    indices = payload.get("indices") or {}
    sh_idx = indices.get("000001") or {}
    sent = payload.get("sentiment") or {}
    s_score = sent.get("score")
    s_label = str(sent.get("label") or "")
    delayed = bool(payload.get("delayed", False))
    target_date = str(payload.get("target_trade_date") or "")
    gates = payload.get("decision_gates") or {}
    cands = list(payload.get("candidates") or [])
    qualifying = [c for c in cands if c.get("qualifies_public_rules")]

    if slot == "premarket":
        title = f"08:30 盘前{'(延迟)' if delayed else ''}｜隔夜要闻与盯盘重点"
        headline = f"上日上证{_fmt_pct(sh_idx.get('pct_chg'))}，盘前看隔夜消息和持仓防守线，开盘前不盲目追高。"
        subline = "聚焦竞价承接与昨日强板块延续性"
    elif slot == "auction":
        sh_pct = _fmt_pct(sh_idx.get("pct_chg"))
        now_hhmm = str(payload.get("run_time_bj") or "09:26")[11:16] or "09:26"
        title = (
            f"{now_hhmm} 开盘初段快报(竞价延迟)｜上证{sh_pct}"
            if delayed
            else f"09:26 竞价｜上证{sh_pct} 关注前排封单"
        )
        headline = f"上证竞价{sh_pct}，早盘前15分钟分歧大，只看承接不急着追高。"
        subline = "重点看主板前排封单金额与核心板块竞价强度"
    elif slot == "midday":
        s_txt = f"{s_score:.0f}" if s_score is not None else "--"
        blocked = list(gates.get("blocked_reasons") or [])
        market_ok = bool(gates.get("market_ok", gates.get("sentiment_ok", True)))
        if gates.get("buy_cutoff_hit"):
            title = f"11:35(超时禁买) 午盘不买｜大盘情绪{s_txt}"
            headline = "已过午盘买入截止线(12:55)，本时段不再生成新买单，留到14:30尾盘再看。"
        elif not market_ok:
            why = "；".join(blocked[:2]) or "早盘大盘未通过严门槛闸门"
            title = f"11:35 午盘不买｜大盘情绪{s_txt}"
            headline = f"午盘不买（{why}），管住手留到14:30尾盘再确认。"
        elif qualifying:
            title = f"11:35 午盘达标{len(qualifying)}只主板候选｜大盘情绪{s_txt}"
            headline = f"早盘情绪{s_txt}分且防骗炮过关，筛出{len(qualifying)}只午盘主板股，按你的本金算仓后可在13:00午后挂单。"
        else:
            title = f"11:35 午盘不买｜大盘情绪{s_txt}"
            headline = "午盘不买（暂无同时通过早盘均价线、上影承接、得分≥76与涨停空间的主板股），留到14:30尾盘再看。"
        subline = "双引擎协同：午盘严门槛防骗炮，老仓止损/止盈与板块退潮同步检查"
    elif slot == "close_decision":
        s_txt = f"{s_score:.0f}" if s_score is not None else "--"
        blocked = list(gates.get("blocked_reasons") or [])
        market_ok = bool(gates.get("market_ok", gates.get("sentiment_ok", True)))
        if gates.get("buy_cutoff_hit"):
            title = f"14:30(超时禁买) 不买｜大盘情绪{s_txt}"
            headline = "已过尾盘买入截止线，本时段不再生成新买单，先观望。"
        elif not market_ok:
            why = "；".join(blocked[:2]) or "大盘趋势或情绪未达开仓条件"
            title = f"14:30 不买｜大盘情绪{s_txt}"
            headline = f"今天不买（{why}），管住手先观望。"
        elif qualifying:
            title = f"14:30 达标{len(qualifying)}只主板候选｜大盘情绪{s_txt}"
            headline = f"大盘情绪{s_txt}分且趋势处于进攻期，筛选出{len(qualifying)}只达标主板股，按你的本金自动算仓。"
        else:
            title = f"14:30 不买｜大盘情绪{s_txt}"
            headline = "今天不买（暂无同时满足板块阶段、得分与涨停空间的主板标的），先观望。"
        subline = "填好你的本金后自动算仓，涨6%抬保本、涨10%移动止盈、破10日线走"
    elif slot == "afterhours":
        s_txt = f"{s_score:.0f}" if s_score is not None else "--"
        metrics = sent.get("metrics") or {}
        up_cnt = int(metrics.get("up_count") or 0)
        down_cnt = int(metrics.get("down_count") or 0)
        vol_ratio = metrics.get("vol_ratio_20d")
        vol_tag = "放量" if (vol_ratio is not None and float(vol_ratio) >= 1.05) else ("缩量" if (vol_ratio is not None and float(vol_ratio) <= 0.85) else "平量")
        breadth_tag = "普涨" if up_cnt > down_cnt * 1.4 else ("普跌" if down_cnt > up_cnt * 1.4 else "分化")
        clean_label = _strip_nested_parens(s_label) or "收盘复盘"
        if s_score is not None and float(s_score) < 30:
            title = f"{breadth_tag}{vol_tag}冰点，明日先守空仓等企稳"
        elif s_score is not None and float(s_score) >= 65:
            title = f"{breadth_tag}{vol_tag}走强，明日盯紧主线前排承接"
        elif s_score is not None and float(s_score) >= 45:
            title = f"盘面{breadth_tag}偏暖，明日去弱留强看核心"
        else:
            title = f"盘面{breadth_tag}{vol_tag}偏冷，明日管住手少折腾"
        headline = f"收盘情绪 {s_txt}/100 · {clean_label}，今日行情与公开验证净值已结算。"
        subline = "下拉查看五大指数、情绪拆解、主线板块、账户战报与明日计划"
    elif slot == "weekend":
        title = f"周日要闻｜下周重点关注（下个交易日{target_date}）"
        headline = f"周末重磅消息梳理完毕，下个交易日（{target_date}）盘前看竞价承接，不盲目追高。"
        subline = "重点跟踪政策催化与主线板块情绪变化"
    else:
        raise ValueError(f"未知槽位: {slot}")

    assert_no_ai_cliches(f"{title}\n{headline}\n{subline}")
    return {"title": title, "headline": headline, "subline": subline}
