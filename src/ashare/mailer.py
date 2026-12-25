"""QQ Mail SMTP SSL (port 465) sender with strict secret redaction."""

from __future__ import annotations

import os
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Any, Iterable, Mapping

from ashare.config import now_beijing

DEFAULT_SMTP_HOST = "smtp.qq.com"
DEFAULT_SMTP_PORT = 465
DEFAULT_TIMEOUT_SEC = 20


class MailConfigError(RuntimeError):
    """Raised when required mail environment variables are missing or invalid."""


class MailSendError(RuntimeError):
    """Raised when SMTP connection, login, or delivery fails."""


@dataclass(frozen=True)
class MailConfig:
    mail_from: str
    mail_code: str
    mail_to: tuple[str, ...]
    smtp_host: str = DEFAULT_SMTP_HOST
    smtp_port: int = DEFAULT_SMTP_PORT
    timeout_sec: int = DEFAULT_TIMEOUT_SEC


def redact_secrets(text: str, secrets: Iterable[str]) -> str:
    """Replace any non-empty secret substring with a safe redaction marker."""
    masked = text
    for secret in secrets:
        if secret:
            masked = masked.replace(secret, "***REDACTED***")
    return masked


def load_mail_config(
    env: Mapping[str, str] | None = None,
    *,
    smtp_host: str = DEFAULT_SMTP_HOST,
    smtp_port: int = DEFAULT_SMTP_PORT,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
) -> MailConfig:
    """Load QQ mail settings strictly from MAIL_FROM, MAIL_CODE, MAIL_TO."""
    source = os.environ if env is None else env
    mail_from = source.get("MAIL_FROM", "").strip()
    mail_code = source.get("MAIL_CODE", "").strip()
    raw_to = source.get("MAIL_TO", "").strip()

    missing = []
    if not mail_from:
        missing.append("MAIL_FROM")
    if not mail_code:
        missing.append("MAIL_CODE")
    if not raw_to:
        missing.append("MAIL_TO")

    if missing:
        raise MailConfigError(
            "缺少邮箱环境变量: "
            + ", ".join(missing)
            + "。请在运行环境（云端 Project Settings -> Environment -> Environment variables）配置，切勿写入代码或仓库。"
        )

    recipients = tuple(addr.strip() for addr in raw_to.split(",") if addr.strip())
    if not recipients:
        raise MailConfigError("环境变量 MAIL_TO 为空或格式无效。")

    return MailConfig(
        mail_from=mail_from,
        mail_code=mail_code,
        mail_to=recipients,
        smtp_host=smtp_host,
        smtp_port=smtp_port,
        timeout_sec=timeout_sec,
    )


def build_email_message(subject: str, body: str, config: MailConfig) -> EmailMessage:
    """Build a concise plain-text UTF-8 email suitable for mobile viewing."""
    clean_subject = " ".join(subject.strip().splitlines())
    clean_body = body.strip()
    if not clean_subject:
        raise ValueError("邮件标题不能为空。")
    if not clean_body:
        raise ValueError("邮件正文不能为空。")

    msg = EmailMessage()
    msg["From"] = config.mail_from
    msg["To"] = ", ".join(config.mail_to)
    msg["Subject"] = clean_subject
    msg.set_content(clean_body, subtype="plain", charset="utf-8")
    return msg


def send_email(
    subject: str,
    body: str,
    *,
    config: MailConfig | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Send a plain-text email via QQ Mail SMTP_SSL (port 465)."""
    cfg = config or load_mail_config()
    msg = build_email_message(subject, body, cfg)
    ts_bj = now_beijing().strftime("%Y-%m-%d %H:%M:%S+08:00")

    result = {
        "sent": False,
        "dry_run": dry_run,
        "subject": msg["Subject"],
        "from": cfg.mail_from,
        "to": list(cfg.mail_to),
        "smtp_host": cfg.smtp_host,
        "smtp_port": cfg.smtp_port,
        "body_chars": len(body.strip()),
        "timestamp_bj": ts_bj,
    }
    if dry_run:
        return result

    ssl_context = ssl.create_default_context()
    try:
        with smtplib.SMTP_SSL(
            cfg.smtp_host,
            cfg.smtp_port,
            timeout=cfg.timeout_sec,
            context=ssl_context,
        ) as server:
            server.login(cfg.mail_from, cfg.mail_code)
            server.send_message(msg)
    except Exception as exc:  # noqa: BLE001 - wrap all socket/SSL/SMTP failures safely
        safe_msg = redact_secrets(f"{type(exc).__name__}: {exc}", [cfg.mail_code])
        raise MailSendError(
            f"QQ 邮箱发信失败（{cfg.smtp_host}:{cfg.smtp_port} SSL）：{safe_msg}"
        ) from None

    result["sent"] = True
    return result


def send_error_alert(
    slot_label: str,
    reason: str,
    details: str = "",
    *,
    config: MailConfig | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Send a short failure alert email; never fall back to stale or fabricated data."""
    short_reason = " ".join(reason.strip().split())[:32] or "未知错误"
    subject = f"[异常] {slot_label} 运行失败｜{short_reason}"
    ts_bj = now_beijing().strftime("%Y-%m-%d %H:%M")

    lines = [
        f"时间：{ts_bj}（北京时间）",
        f"任务：{slot_label}",
        f"失败原因：{reason.strip()}",
    ]
    if details.strip():
        lines.append("")
        lines.append("排查信息：")
        lines.append(details.strip()[:600])
    lines.extend(
        [
            "",
            "处理说明：关键数据缺失或运行异常，本次已中止正常建议，绝不使用旧数据或编造数据凑数。",
        ]
    )
    return send_email(subject, "\n".join(lines), config=config, dry_run=dry_run)
