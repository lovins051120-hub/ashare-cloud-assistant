"""Repository paths, Beijing timezone, and validated JSON configuration loaders."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

# Fixed UTC+8 avoids OS tzdata issues on minimal Windows/Linux runners (China has no DST).
BEIJING_TZ = timezone(timedelta(hours=8))
REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = REPO_ROOT / "config"
DATA_DIR = REPO_ROOT / "data"


class AccountConfigError(ValueError):
    """Raised when account rules, fee caps, or custom initial capital are invalid or unset."""


def now_beijing() -> datetime:
    """Return current timezone-aware datetime in Asia/Shanghai (UTC+8)."""
    return datetime.now(BEIJING_TZ)


def load_json_config(filename: str) -> dict[str, Any]:
    """Load a JSON config file from the repository config/ directory."""
    path = CONFIG_DIR / filename
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def load_settings() -> dict[str, Any]:
    return load_json_config("settings.json")


def _parse_positive_capital(raw: Any, label: str) -> float:
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        raise AccountConfigError(f"{label} 不是合法数字: {raw!r}") from exc
    if val <= 0:
        raise AccountConfigError(f"{label} 必须大于 0，当前为 {val}")
    return round(val, 2)


def validate_account_config(cfg: Mapping[str, Any]) -> dict[str, Any]:
    """Validate static account rules and fee invariants (allows initial_capital=None)."""
    if not isinstance(cfg, Mapping):
        raise AccountConfigError("account.json 格式无效，必须为 JSON 对象。")

    if cfg.get("initial_capital") is not None:
        _parse_positive_capital(cfg["initial_capital"], "config/account.json.initial_capital")

    max_positions = int(cfg.get("max_positions", 0))
    lot_size = int(cfg.get("lot_size", 0))
    if max_positions < 1:
        raise AccountConfigError(f"max_positions 必须 >= 1，当前为 {max_positions}")
    if lot_size < 1 or lot_size % 100 != 0:
        raise AccountConfigError(f"lot_size 必须为 100 的正整数倍，当前为 {lot_size}")

    fees = cfg.get("fees")
    if not isinstance(fees, Mapping):
        raise AccountConfigError("account.json 缺少 fees 配置段。")

    r_c = float(fees.get("commission_rate", -1))
    c_min = float(fees.get("commission_min", -1))
    r_t = float(fees.get("transfer_fee_rate", -1))
    r_s = float(fees.get("sell_stamp_duty_rate", -1))
    f_max = float(fees.get("max_roundtrip_fee_pct", -1))
    slip = float(fees.get("slippage_one_way_pct", -1))

    if any(x < 0 for x in (r_c, c_min, r_t, r_s, slip)):
        raise AccountConfigError("fees 费率与滑点参数均不得为负数。")

    min_theoretical_rt = 2.0 * r_c + 2.0 * r_t + r_s
    if f_max <= min_theoretical_rt:
        raise AccountConfigError(
            f"fees.max_roundtrip_fee_pct ({f_max:.6f}) 必须严格大于 "
            f"2*commission_rate + 2*transfer_fee_rate + sell_stamp_duty_rate ({min_theoretical_rt:.6f})。"
        )

    return dict(cfg)


def load_account_config() -> dict[str, Any]:
    """Load and validate static account rules/fees (does not require initial_capital to be set)."""
    return validate_account_config(load_json_config("account.json"))


def resolve_initial_capital(
    account_cfg: Mapping[str, Any] | None = None,
    *,
    cli_capital: float | int | str | None = None,
    state_cfg: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
) -> float:
    """Resolve custom initial capital with strict priority and ZERO hardcoded default.

    Priority:
      1. Explicit CLI --capital (for init / backtest override)
      2. Existing data/paper_account/state.json.initial_capital (runtime SSOT once initialized)
      3. Environment variable INITIAL_CAPITAL (e.g. GitHub Actions vars.INITIAL_CAPITAL)
      4. config/account.json.initial_capital
      5. Raise AccountConfigError (never silently fall back to any hardcoded amount)
    """
    if cli_capital is not None and str(cli_capital).strip() != "":
        return _parse_positive_capital(cli_capital, "命令行参数 --capital")

    if state_cfg is not None and state_cfg.get("initial_capital") is not None:
        return _parse_positive_capital(state_cfg["initial_capital"], "账本 state.json.initial_capital")

    env_map = os.environ if env is None else env
    raw_env = str(env_map.get("INITIAL_CAPITAL", "")).strip()
    if raw_env:
        return _parse_positive_capital(raw_env, "环境变量 INITIAL_CAPITAL")

    cfg = account_cfg if account_cfg is not None else load_account_config()
    if cfg.get("initial_capital") is not None:
        return _parse_positive_capital(cfg["initial_capital"], "config/account.json.initial_capital")

    raise AccountConfigError(
        "未设置自定义本金：请通过 sync_account.yml（action=init）、"
        "GitHub Actions Repository Variable INITIAL_CAPITAL 或 config/account.json.initial_capital "
        "设置大于 0 的自定义金额。"
    )


def load_etf_watchlist() -> dict[str, Any]:
    return load_json_config("etf_watchlist.json")
