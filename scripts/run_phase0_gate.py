#!/usr/bin/env python3
"""One-command Phase 0 cloud gate: SMTP 465 test mail + 9-category source probe + git push check."""

from __future__ import annotations

import argparse
import json
import os
import platform
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
SCRIPTS_DIR = REPO_ROOT / "scripts"
for p in (SRC_DIR, SCRIPTS_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import probe_sources  # noqa: E402
from ashare.config import DATA_DIR, now_beijing  # noqa: E402
from ashare.mailer import (  # noqa: E402
    MailConfigError,
    MailSendError,
    redact_secrets,
    send_email,
)


def classify_mail_error(message: str) -> str:
    """Provide concrete remediation advice for common cloud QQ SMTP errors."""
    low = message.lower()
    if "缺少邮箱环境变量" in message:
        return "请在 GitHub 仓库 Settings -> Secrets and variables -> Actions 填入 MAIL_FROM、MAIL_CODE、MAIL_TO。"
    if "535" in low or "auth" in low or "login" in low or "authentication" in low:
        return "QQ 邮箱拒绝登录：请确认 MAIL_CODE 是 16 位 SMTP 授权码（不是 QQ 密码），且 QQ 邮箱设置中已开启 POP3/SMTP 服务。"
    if any(k in low for k in ("timed out", "timeout", "connection refused", "network is unreachable", "errno 101", "errno 110")):
        return "GitHub Actions 运行环境无法直连 smtp.qq.com:465（可能被防火墙拦截或超时）：请检查网络或 QQ 邮箱端口 465 连通性。"
    return "请核对网络连通性、MAIL_FROM/MAIL_TO 格式以及 QQ 邮箱安全策略。"


def check_mail(source: str, dry_run: bool = False) -> dict[str, Any]:
    source_zh = "定时任务触发" if source == "automation" else "手动触发"
    now_str = now_beijing().strftime("%Y-%m-%d %H:%M:%S")
    env_tag = f"{platform.system()} / Python {platform.python_version()}"
    subject = f"测试成功｜A股助手云端Phase0发信正常（{source_zh}）"
    body = "\n".join(
        [
            f"结论：QQ 邮箱发信门禁测试通过（{source_zh}）。",
            f"时间：{now_str}（北京时间）",
            f"运行环境：{env_tag}",
            "发信通道：smtp.qq.com:465 (SSL)",
        ]
    )
    try:
        res = send_email(subject, body, dry_run=dry_run)
        return {"ok": True, "detail": res, "advice": ""}
    except (MailConfigError, MailSendError, ValueError) as exc:
        msg = str(exc)
        return {"ok": False, "error": msg, "advice": classify_mail_error(msg)}


def _build_git_env_with_askpass(gh_token: str) -> tuple[dict[str, str], Path | None]:
    """Return subprocess env using an ephemeral GIT_ASKPASS script so GH_TOKEN never hits .git/config."""
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    if not gh_token:
        return env, None

    is_win = platform.system().lower().startswith("win")
    suffix = ".bat" if is_win else ".sh"
    with tempfile.NamedTemporaryFile("w", delete=False, suffix=suffix, encoding="utf-8") as fh:
        if is_win:
            fh.write(
                "@echo off\r\n"
                "echo %~1 | findstr /I \"Username\" >nul && (echo x-access-token & exit /b 0)\r\n"
                "echo %GH_TOKEN%\r\n"
            )
        else:
            fh.write(
                "#!/bin/sh\n"
                "case \"$1\" in\n"
                "  *Username*) printf '%s\\n' 'x-access-token' ;;\n"
                "  *) printf '%s\\n' \"$GH_TOKEN\" ;;\n"
                "esac\n"
            )
        helper_path = Path(fh.name)
    if not is_win:
        helper_path.chmod(stat.S_IRWXU)
    env["GIT_ASKPASS"] = str(helper_path)
    return env, helper_path


def check_git_push(remote: str = "origin", branch: str = "main") -> dict[str, Any]:
    """Verify remote exists and unattended `git push --dry-run` is authorized."""
    gh_token = os.environ.get("GH_TOKEN", "").strip()
    secrets = [gh_token] if gh_token else []
    helper_path: Path | None = None
    try:
        r_remote = subprocess.run(
            ["git", "remote", "get-url", remote],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if r_remote.returncode != 0:
            return {
                "ok": False,
                "error": f"未配置远程仓库 `{remote}`。",
                "advice": "先关联私有仓库（git remote add origin https://github.com/lovins051120-hub/ashare-cloud-assistant.git）。",
            }
        git_env, helper_path = _build_git_env_with_askpass(gh_token)
        r_push = subprocess.run(
            ["git", "push", "--dry-run", remote, f"HEAD:{branch}"],
            cwd=REPO_ROOT,
            env=git_env,
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
        if r_push.returncode != 0:
            raw_err = (r_push.stderr or r_push.stdout).strip()[:240]
            err = redact_secrets(raw_err, secrets)
            return {
                "ok": False,
                "error": f"git push --dry-run 失败: {err}",
                "advice": "请检查 GitHub Actions 工作流是否声明 permissions: contents: write，或本地 git 凭据是否已登录。",
            }
        return {"ok": True, "remote": remote, "branch": branch, "used_gh_token": bool(gh_token), "advice": ""}
    except Exception as exc:  # noqa: BLE001
        err = redact_secrets(f"{type(exc).__name__}: {exc}", secrets)
        return {"ok": False, "error": err, "advice": "检查 git 是否安装及网络连通性。"}
    finally:
        if helper_path and helper_path.exists():
            try:
                helper_path.unlink()
            except OSError:
                pass


def build_summary_mail(summary: dict[str, Any]) -> tuple[str, str]:
    """Format a concise mobile-friendly Phase 0 cloud verification summary email."""
    gate_ok = summary["gate_passed"]
    checks = summary["checks"]
    probes = checks.get("probes") or {}
    passed_c = probes.get("passed_categories", 0)
    total_c = probes.get("total_categories", 0)
    tag = "通过" if gate_ok else "存在阻塞项"
    subject = f"Phase0云端体检{tag}｜数据源{passed_c}/{total_c}"

    lines = [
        f"结论：Phase 0 云端门禁{'全部通过，可继续开发 Phase 1-5' if gate_ok else '未全部通过，请先看下面阻塞项'}。",
        f"体检时间：{summary['checked_at_bj']}（北京时间）",
        f"运行环境：{summary['platform']}（触发方式：{summary['source']}）",
        "",
        "【核心通道】",
        f"- QQ邮箱(465 SSL)：{'通过' if (checks.get('mail') or {}).get('ok') else '失败'}",
        f"- 私库回写(git push)：{'通过' if (checks.get('git_push') or {}).get('ok') else '失败 - ' + str((checks.get('git_push') or {}).get('error', ''))[:80]}",
    ]
    if probes:
        lines.append("")
        lines.append(f"【9类国内数据源体检（{passed_c}/{total_c}）】")
        for cat, info in (probes.get("categories") or {}).items():
            ok_flag = "通过" if info.get("ok") else "失败"
            sources = " / ".join(info.get("working_sources") or []) or "主备均不可达"
            lines.append(f"- {cat}：{ok_flag}（{sources}）")
    return subject, "\n".join(lines)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="一键执行 Phase 0 门禁全套检查")
    parser.add_argument("--source", choices=("manual", "automation"), default="manual")
    parser.add_argument("--dry-run-mail", action="store_true", help="发信仅做干跑校验")
    parser.add_argument("--skip-mail", action="store_true", help="跳过发信检查")
    parser.add_argument("--skip-probes", action="store_true", help="跳过 9 类数据源探针")
    parser.add_argument("--skip-git", action="store_true", help="跳过 git push --dry-run 检查")
    parser.add_argument(
        "--send-summary-mail",
        action="store_true",
        help="体检全部结束后，再把完整体检结果汇总发一封邮件到手机",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DATA_DIR / "phase0_gate_report.json",
        help="保存完整门禁报告路径",
    )
    parser.add_argument("--no-save", action="store_true", help="不写磁盘报告")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    checks: dict[str, Any] = {}

    if not args.skip_mail:
        checks["mail"] = check_mail(args.source, dry_run=args.dry_run_mail)
    if not args.skip_probes:
        probe_report = probe_sources.run_all_probes()
        probe_sources.print_summary(probe_report)
        checks["probes"] = {
            "ok": probe_report["all_categories_passed"],
            "passed_categories": probe_report["passed_categories"],
            "total_categories": probe_report["total_categories"],
            "failed_categories": probe_report["failed_categories"],
            "categories": probe_report["categories"],
        }
    if not args.skip_git:
        checks["git_push"] = check_git_push()

    all_ok = all(bool(v.get("ok")) for v in checks.values()) if checks else False
    summary = {
        "checked_at_bj": now_beijing().strftime("%Y-%m-%d %H:%M:%S+08:00"),
        "platform": f"{platform.system()} / Python {platform.python_version()}",
        "source": args.source,
        "gate_passed": all_ok,
        "checks": checks,
    }

    if args.send_summary_mail and not args.skip_mail and (checks.get("mail") or {}).get("ok"):
        sub, body = build_summary_mail(summary)
        try:
            send_email(sub, body, dry_run=args.dry_run_mail)
            summary["summary_mail_sent"] = not args.dry_run_mail
        except (MailConfigError, MailSendError, ValueError) as exc:
            summary["summary_mail_error"] = str(exc)

    print("\n" + "=" * 88)
    print(f"PHASE 0 门禁总判定: {'PASS (全部通过，可进入 Phase 1)' if all_ok else 'BLOCKED (未通过，请先处理下列阻塞项)'}")
    for key, val in checks.items():
        status = "PASS" if val.get("ok") else "FAIL"
        line = f"  - [{status}] {key}"
        if not val.get("ok"):
            err = val.get("error") or f"失败类别: {val.get('failed_categories')}"
            line += f" -> {err}"
        print(line)
        if not val.get("ok") and val.get("advice"):
            print(f"           处理建议: {val['advice']}")
    print("=" * 88)

    if not args.no_save:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"门禁报告已保存: {args.output}")

    step_summary = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if step_summary:
        sub, body = build_summary_mail(summary)
        try:
            with Path(step_summary).open("a", encoding="utf-8") as sfh:
                sfh.write(f"## {sub}\n\n```\n{body}\n```\n")
        except OSError:
            pass

    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
