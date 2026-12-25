"""Unit tests for Phase 0/1: QQ mailer redaction, custom capital config validation, and probe gating."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from ashare.config import (
    AccountConfigError,
    load_account_config,
    load_etf_watchlist,
    load_settings,
    resolve_initial_capital,
    validate_account_config,
)
from ashare.mailer import (
    REDACTED,
    MailConfig,
    MailConfigError,
    MailSendError,
    load_mail_config,
    redact_secrets,
    send_email,
    send_error_alert,
)


def _load_probe_module():
    probe_path = Path(__file__).resolve().parents[1] / "scripts" / "probe_sources.py"
    spec = importlib.util.spec_from_file_location("probe_sources", probe_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["probe_sources"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_config_defaults_match_user_constraints() -> None:
    settings = load_settings()
    account = load_account_config()
    etfs = load_etf_watchlist()

    # Zero hardcoded default capital (user supplies custom capital)
    assert account["initial_capital"] is None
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
    assert settings["mail"]["smtp_host"] == "smtp.qq.com"
    assert settings["mail"]["smtp_port"] == 465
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


def test_custom_capital_resolution_and_fee_validation() -> None:
    account = load_account_config()

    # Empty everywhere -> AccountConfigError (no hardcoded 6400 fallback)
    with pytest.raises(AccountConfigError):
        resolve_initial_capital(account, env={})

    # Invalid capital <= 0 or non-numeric -> AccountConfigError
    with pytest.raises(AccountConfigError):
        resolve_initial_capital(account, env={"INITIAL_CAPITAL": "0"})
    with pytest.raises(AccountConfigError):
        resolve_initial_capital(account, env={"INITIAL_CAPITAL": "-500"})
    with pytest.raises(AccountConfigError):
        resolve_initial_capital(account, env={"INITIAL_CAPITAL": "abc"})

    # Priority: cli > state > env > account.json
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


def test_load_mail_config_missing_vars_raises_without_secrets() -> None:
    with pytest.raises(MailConfigError) as exc_info:
        load_mail_config({"MAIL_FROM": "a@qq.com"})
    msg = str(exc_info.value)
    assert "MAIL_CODE" in msg
    assert "MAIL_TO" in msg
    assert "GitHub" in msg
    assert "a@qq.com" not in msg


def test_send_email_uses_qq_ssl_465_and_redacts_all_secrets() -> None:
    cfg = MailConfig(
        mail_from="sender@qq.com",
        mail_code="SUPER_SECRET_QQ_AUTH_999",
        mail_to=("recv@qq.com",),
    )

    mock_server = MagicMock()
    mock_cm = MagicMock()
    mock_cm.__enter__.return_value = mock_server

    with patch("smtplib.SMTP_SSL", return_value=mock_cm) as smtp_cls:
        res = send_email("14:30 不买｜大盘情绪42", "今天不买，先观望。", config=cfg)
        assert res["sent"] is True
        assert res["from"] == REDACTED
        assert res["to"] == [REDACTED]
        assert "sender@qq.com" not in str(res)
        assert "recv@qq.com" not in str(res)
        smtp_cls.assert_called_once()
        args, kwargs = smtp_cls.call_args
        assert args[:2] == ("smtp.qq.com", 465)
        assert kwargs["timeout"] == 20
        mock_server.login.assert_called_once_with("sender@qq.com", "SUPER_SECRET_QQ_AUTH_999")
        mock_server.send_message.assert_called_once()

    err_text = "auth failed for sender@qq.com / recv@qq.com / SUPER_SECRET_QQ_AUTH_999"
    with patch("smtplib.SMTP_SSL", side_effect=OSError(err_text)):
        with pytest.raises(MailSendError) as err:
            send_email("测试", "正文", config=cfg)
        msg = str(err.value)
        assert "SUPER_SECRET_QQ_AUTH_999" not in msg
        assert "sender@qq.com" not in msg
        assert "recv@qq.com" not in msg
        assert REDACTED in msg


def test_send_error_alert_format_and_body_redaction() -> None:
    cfg = MailConfig(
        mail_from="sender@qq.com",
        mail_code="AUTH_SECRET_777",
        mail_to=("recv@qq.com",),
    )
    captured: list[str] = []

    def _capture_send(subject: str, body: str, **kwargs):
        captured.extend([subject, body])
        return {"sent": False, "dry_run": True, "subject": subject, "from": REDACTED, "to": [REDACTED]}

    with patch("ashare.mailer.send_email", side_effect=_capture_send):
        res = send_error_alert(
            "14:30 尾盘",
            "接口错误 AUTH_SECRET_777",
            "details sender@qq.com recv@qq.com",
            config=cfg,
            dry_run=True,
        )
    assert res["dry_run"] is True
    assert res["subject"].startswith("[异常] 14:30 尾盘 运行失败｜")
    assert "AUTH_SECRET_777" not in captured[0]
    assert "AUTH_SECRET_777" not in captured[1]
    assert "sender@qq.com" not in captured[1]
    assert "recv@qq.com" not in captured[1]
    assert REDACTED in captured[1]


def test_redact_secrets() -> None:
    assert redact_secrets("token=abc123 ok", ["abc123", ""]) == f"token={REDACTED} ok"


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


def test_phase0_gate_error_classification() -> None:
    gate_path = Path(__file__).resolve().parents[1] / "scripts" / "run_phase0_gate.py"
    spec = importlib.util.spec_from_file_location("run_phase0_gate", gate_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["run_phase0_gate"] = mod
    spec.loader.exec_module(mod)

    assert "Secrets" in mod.classify_mail_error("缺少邮箱环境变量: MAIL_FROM")
    assert "16 位 SMTP 授权码" in mod.classify_mail_error("SMTPAuthenticationError: 535 Login fail")
    assert "465" in mod.classify_mail_error("TimeoutError: timed out")

    sub, body = mod.build_summary_mail(
        {
            "checked_at_bj": "2026-12-25 14:45:00+08:00",
            "platform": "Linux / Python 3.12",
            "source": "automation",
            "gate_passed": True,
            "checks": {
                "mail": {"ok": True},
                "git_push": {"ok": True},
                "probes": {
                    "ok": True,
                    "passed_categories": 9,
                    "total_categories": 9,
                    "categories": {"1_同花顺个股热榜": {"ok": True, "working_sources": ["同花顺个股热榜"]}},
                },
            },
        }
    )
    assert "Phase0云端体检通过" in sub
    assert "9/9" in sub
    assert "同花顺个股热榜" in body
