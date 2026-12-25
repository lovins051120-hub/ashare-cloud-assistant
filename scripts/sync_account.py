#!/usr/bin/env python3
"""Audit-safe manual paper account synchronization CLI (used locally and by sync_account.yml)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ashare.account.paper import (  # noqa: E402
    DEFAULT_ACCOUNT_DIR,
    PaperAccountError,
    apply_deposit,
    apply_remove_position,
    apply_set_position,
    apply_unlock_drawdown,
    apply_withdraw,
    init_account_state,
    load_account_state,
    save_account_state,
)
from ashare.config import load_account_config, now_beijing  # noqa: E402


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="模拟账户人工同步（建账/出入金/调持仓/解熔断）")
    parser.add_argument(
        "--action",
        required=True,
        choices=("init", "deposit", "withdraw", "set-position", "remove-position", "unlock-drawdown"),
        help="同步动作",
    )
    parser.add_argument("--account-dir", type=Path, default=DEFAULT_ACCOUNT_DIR)
    parser.add_argument("--date", default="", help="记账日期 YYYY-MM-DD（默认北京时间今日）")
    parser.add_argument("--capital", type=float, default=None, help="init: 自定义初始本金（元）")
    parser.add_argument("--amount", type=float, default=None, help="deposit/withdraw: 金额（元）")
    parser.add_argument("--code", default="", help="set-position/remove-position: 6位股票代码")
    parser.add_argument("--name", default="", help="set-position: 股票名称（可选）")
    parser.add_argument("--board-code", default="", help="set-position: 所属东财板块代码 BKxxxx（可选）")
    parser.add_argument("--board-name", default="", help="set-position: 所属板块名称（可选）")
    parser.add_argument("--shares", type=int, default=None, help="set-position: 股数（100整数倍）")
    parser.add_argument("--cost", type=float, default=None, help="set-position: 含买方费用成本价")
    parser.add_argument("--buy-date", default="", help="set-position: 买入日期 YYYY-MM-DD")
    parser.add_argument("--stop-loss", type=float, default=None, help="set-position: 止损价（省略默认-5%%）")
    parser.add_argument("--take-profit", type=float, default=None, help="set-position: 止盈价（省略默认+8%%）")
    parser.add_argument("--adjust-cash", action="store_true", help="set-position: 是否同步扣减可用现金")
    parser.add_argument("--sell-price", type=float, default=None, help="remove-position: 实盘卖出价")
    parser.add_argument("--note", default="", help="备注说明")
    parser.add_argument("--reason", default="", help="unlock-drawdown: 人工复盘说明")
    parser.add_argument("--force-reset", action="store_true", help="init: 强制重置已有非空持仓账本")
    return parser.parse_args(argv)


def _require_state(account_dir: Path) -> dict:
    state = load_account_state(account_dir)
    if state is None:
        raise PaperAccountError("尚未建账，请先执行 --action init --capital <自定义金额>。")
    return state


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    as_of_date = args.date.strip() or now_beijing().strftime("%Y-%m-%d")

    try:
        if args.action == "init":
            if args.capital is None or args.capital <= 0:
                raise PaperAccountError("init 必须提供大于 0 的 --capital 自定义初始本金。")
            existing = load_account_state(args.account_dir)
            if existing and existing.get("positions") and not args.force_reset:
                raise PaperAccountError("当前账本仍有持仓，拒绝直接 init 重置；请先清仓或加 --force-reset。")
            state = init_account_state(args.capital, as_of_date=as_of_date)
            save_account_state(state, args.account_dir)
            out = {"ok": True, "action": "init", "initial_capital": state["initial_capital"], "as_of_date": as_of_date}

        elif args.action == "deposit":
            if args.amount is None:
                raise PaperAccountError("deposit 必须提供 --amount。")
            state = _require_state(args.account_dir)
            audit = apply_deposit(state, amount=args.amount, as_of_date=as_of_date, note=args.note, account_dir=args.account_dir)
            out = {"ok": True, "action": "deposit", "cash": state["cash"], "unit_nav": state["unit_nav"], "trade_id": audit["trade_id"]}

        elif args.action == "withdraw":
            if args.amount is None:
                raise PaperAccountError("withdraw 必须提供 --amount。")
            state = _require_state(args.account_dir)
            audit = apply_withdraw(state, amount=args.amount, as_of_date=as_of_date, note=args.note, account_dir=args.account_dir)
            out = {"ok": True, "action": "withdraw", "cash": state["cash"], "unit_nav": state["unit_nav"], "trade_id": audit["trade_id"]}

        elif args.action == "set-position":
            if not args.code or args.shares is None or args.cost is None or not args.buy_date:
                raise PaperAccountError("set-position 必须提供 --code、--shares、--cost 与 --buy-date。")
            state = _require_state(args.account_dir)
            audit = apply_set_position(
                state,
                code=args.code,
                shares=args.shares,
                cost=args.cost,
                buy_date=args.buy_date,
                as_of_date=as_of_date,
                name=args.name,
                board_code=args.board_code,
                board_name=args.board_name,
                stop_loss=args.stop_loss,
                take_profit=args.take_profit,
                adjust_cash=args.adjust_cash,
                note=args.note,
                account_dir=args.account_dir,
            )
            out = {"ok": True, "action": "set-position", "code": args.code, "cash": state["cash"], "unit_nav": state["unit_nav"], "trade_id": audit["trade_id"]}

        elif args.action == "remove-position":
            if not args.code or args.sell_price is None:
                raise PaperAccountError("remove-position 必须提供 --code 与 --sell-price。")
            state = _require_state(args.account_dir)
            cfg = load_account_config()
            trade = apply_remove_position(
                state,
                code=args.code,
                sell_price=args.sell_price,
                as_of_date=as_of_date,
                account_cfg=cfg,
                note=args.note,
                account_dir=args.account_dir,
            )
            out = {"ok": True, "action": "remove-position", "code": args.code, "cash": state["cash"], "realized_pnl": trade["realized_pnl"], "trade_id": trade["trade_id"]}

        elif args.action == "unlock-drawdown":
            reason = args.reason.strip() or args.note.strip()
            state = _require_state(args.account_dir)
            audit = apply_unlock_drawdown(state, reason=reason, as_of_date=as_of_date, account_dir=args.account_dir)
            out = {"ok": True, "action": "unlock-drawdown", "buy_paused": state["buy_paused"], "peak_unit_nav": state["peak_unit_nav"], "trade_id": audit["trade_id"]}

        else:
            raise PaperAccountError(f"不支持的操作: {args.action}")

    except PaperAccountError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
