"""Unit tests for open-source config validation, license/cleanup invariants, and source probe gating."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from ashare.config import (
    REPO_ROOT,
    SITE_DATA_DIR,
    SITE_DIR,
    AccountConfigError,
    load_account_config,
    load_etf_watchlist,
    load_settings,
    resolve_initial_capital,
    validate_account_config,
)


def _load_probe_module():
    probe_path = Path(__file__).resolve().parents[1] / "scripts" / "probe_sources.py"
    spec = importlib.util.spec_from_file_location("probe_sources", probe_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["probe_sources"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_config_defaults_match_open_source_constraints() -> None:
    settings = load_settings()
    account = load_account_config()
    etfs = load_etf_watchlist()

    # Zero hardcoded personal capital & zero QQ mail config
    assert "initial_capital" not in account
    assert "mail" not in settings
    assert account["max_positions"] == 2
    assert account["lot_size"] == 100
    assert account["fees"]["commission_rate"] == 0.0005
    assert account["fees"]["commission_min"] == 5.0
    assert account["fees"]["transfer_fee_rate"] == 0.00001
    assert account["fees"]["sell_stamp_duty_rate"] == 0.0005
    assert account["fees"]["max_roundtrip_fee_pct"] == 0.0040
    assert account["fees"]["slippage_one_way_pct"] == 0.0010
    assert account["rules"]["st_limit_change_date"] == "2026-07-06"
    assert account["risk"]["max_drawdown_pause_pct"] == 0.15

    assert settings["filters"]["allowed_prefixes"] == ["60", "00"]
    assert settings["filters"]["min_turnover_rate_pct"] == 1.5
    assert settings["filters"]["unlock_min_free_ratio"] == 0.02
    assert settings["filters"]["preloss_lookback_days"] == 180
    assert settings["benchmark"]["default"] == "000001"
    assert settings["validation"]["min_verified_days"] == 180
    assert settings["validation"]["min_verified_trading_snapshots"] == 120
    assert settings["site"]["history_keep_days"] == 60
    assert settings["site"]["tracked_quotes_lookback_days"] == 15
    assert settings["site"]["public_track_max_positions"] == 2
    assert settings["site"]["public_track_slot_weight"] == 0.50
    assert SITE_DIR == REPO_ROOT / "site"
    assert SITE_DATA_DIR == SITE_DIR / "data"

    assert set(settings["slots"].keys()) == {
        "premarket",
        "auction",
        "midday",
        "close_decision",
        "afterhours",
        "weekend",
    }

    etf_codes = {item["code"] for item in etfs["etfs"]}
    assert "588000" in etf_codes
    assert "588170" in etf_codes  # 科创半导体ETF

    # Open-source cleanup invariants: MIT license exists, legacy mail & single-user sync removed
    assert (REPO_ROOT / "LICENSE").exists()
    assert "MIT License" in (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
    assert not (REPO_ROOT / "src" / "ashare" / "mailer.py").exists()
    assert not (REPO_ROOT / "scripts" / "test_mail.py").exists()
    assert not (REPO_ROOT / "scripts" / "sync_account.py").exists()
    assert not (REPO_ROOT / "scripts" / "run_phase0_gate.py").exists()
    assert not (REPO_ROOT / ".github" / "workflows" / "sync_account.yml").exists()
    assert not (REPO_ROOT / ".github" / "workflows" / "phase0_gate.yml").exists()


def test_custom_capital_resolution_and_fee_validation() -> None:
    account = load_account_config()

    # Empty everywhere -> AccountConfigError (no hardcoded fallback)
    with pytest.raises(AccountConfigError):
        resolve_initial_capital(account, env={})

    # Invalid capital <= 0 or non-numeric -> AccountConfigError
    with pytest.raises(AccountConfigError):
        resolve_initial_capital(account, env={"INITIAL_CAPITAL": "0"})
    with pytest.raises(AccountConfigError):
        resolve_initial_capital(account, env={"INITIAL_CAPITAL": "-500"})
    with pytest.raises(AccountConfigError):
        resolve_initial_capital(account, env={"INITIAL_CAPITAL": "abc"})

    # Priority: cli > state > env > account_cfg
    cfg_with_cap = dict(account, initial_capital=8000.0)
    assert resolve_initial_capital(cfg_with_cap, env={}) == 8000.0
    assert resolve_initial_capital(cfg_with_cap, env={"INITIAL_CAPITAL": "12000"}) == 12000.0
    assert (
        resolve_initial_capital(
            cfg_with_cap,
            state_cfg={"initial_capital": 30000.0},
            env={"INITIAL_CAPITAL": "12000"},
        )
        == 30000.0
    )
    assert (
        resolve_initial_capital(
            cfg_with_cap,
            cli_capital=50000,
            state_cfg={"initial_capital": 30000.0},
            env={"INITIAL_CAPITAL": "12000"},
        )
        == 50000.0
    )

    # Fee cap guard: max_roundtrip_fee_pct <= 2*r_c + 2*r_t + r_s must raise
    bad_cfg = dict(account)
    bad_cfg["fees"] = dict(account["fees"], max_roundtrip_fee_pct=0.0015)
    with pytest.raises(AccountConfigError):
        validate_account_config(bad_cfg)


def test_probe_gate_logic() -> None:
    mod = _load_probe_module()
    results = [
        mod.ProbeResult("1_热榜", "主源", "primary", False, 100, error="timeout"),
        mod.ProbeResult("1_热榜", "备源", "backup", True, 120, count=30, data_date="2026-12-25"),
        mod.ProbeResult("2_公告", "主源", "primary", False, 100, error="403"),
        mod.ProbeResult("2_公告", "备源", "backup", False, 110, error="500"),
    ]
    summary = mod.evaluate_probes(results)
    assert summary["all_categories_passed"] is False
    assert summary["passed_categories"] == 1
    assert summary["total_categories"] == 2
    assert summary["failed_categories"] == ["2_公告"]
    assert summary["categories"]["1_热榜"]["ok"] is True
