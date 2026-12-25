#!/usr/bin/env python3
"""One-command Phase 0 cloud gate: SMTP 465 test mail + 9-category source probe + git push check."""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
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
    send_email,
)


def classify_mail_error(message: str) -> str:
    """Provide concrete remediation advice for common cloud QQ SMTP errors."""
    low = message.lower()
    if "缺少邮箱环境变量" in message:
        return "请在 Antigravity 云端 Project Settings -> Environment -> Environment variables 填入 MAIL_FROM、MAIL_CODE、MAIL_TO。"
    if "535" in low or "auth" in low or "login" in low or "authentication" in low:
        return "QQ 邮箱拒绝登录：请确认 MAIL_CODE 是 16 位 SMTP 授权码（不是 QQ 密码），且 QQ 邮箱设置中已开启 POP3/SMTP 服务。"
    if any(k in low for k in ("timed out", "timeout", "connection refused", "network is unreachable", "errno 101", "errno 110")):
        return "云端容器无法直连 smtp.qq.com:465（可能被云沙箱防火墙拦截或超时）：请停下来改用 HTTPS 发信通道或绑定的 Gmail 转发方案。"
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


def check_git_push(remote: str = "origin", branch: str = "main") -> dict[str, Any]:
    """Verify remote exists and unattended `git push --dry-run` is authorized."""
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
                "advice": "先关联你的 GitHub 私有仓库（git remote add origin <私库URL>）并在云端 Remote 项目挂载该私库。",
            }
        r_push = subprocess.run(
            ["git", "push", "--dry-run", remote, f"HEAD:{branch}"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
        if r_push.returncode != 0:
            err = (r_push.stderr or r_push.stdout).strip()[:240]
            return {
                "ok": False,
                "error": f"git push --dry-run 失败: {err}",
                "advice": "确认云端项目已通过 GitHub OAuth 授权写权限，或给该私有仓库配置最小权限 Fine-grained PAT。",
            }
        return {"ok": True, "remote": remote, "branch": branch, "advice": ""}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "advice": "检查 git 是否安装及网络连通性。"}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="一键执行 Phase 0 门禁全套检查")
    parser.add_argument("--source", choices=("manual", "automation"), default="manual")
    parser.add_argument("--dry-run-mail", action="store_true", help="发信仅做干跑校验")
    parser.add_argument("--skip-mail", action="store_true", help="跳过发信检查")
    parser.add_argument("--skip-probes", action="store_true", help="跳过 9 类数据源探针")
    parser.add_argument("--skip-git", action="store_true", help="跳过 git push --dry-run 检查")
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

    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
