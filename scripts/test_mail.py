#!/usr/bin/env python3
"""Phase 0 step 1: send a test email via QQ Mail SMTP 465 SSL."""

from __future__ import annotations

import argparse
import json
import platform
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ashare.config import now_beijing  # noqa: E402
from ashare.mailer import (  # noqa: E402
    MailConfigError,
    MailSendError,
    send_email,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="发送 A 股助手 QQ 邮箱连通性测试邮件")
    parser.add_argument(
        "--source",
        choices=("manual", "automation"),
        default="manual",
        help="触发方式标签（manual 手动实测 / automation 定时任务实测）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅校验环境变量与邮件拼装，不连接 SMTP 服务器",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    source_zh = "定时任务触发" if args.source == "automation" else "手动触发"
    now_str = now_beijing().strftime("%Y-%m-%d %H:%M:%S")
    env_tag = f"{platform.system()} / Python {platform.python_version()}"

    subject = f"测试成功｜A股助手发信正常（{source_zh}）"
    body = "\n".join(
        [
            f"结论：QQ 邮箱发信通道测试通过（{source_zh}）。",
            f"发信时间：{now_str}（北京时间）",
            f"运行环境：{env_tag}",
            "发信通道：smtp.qq.com:465 (SSL)",
            "",
            "说明：后续盘前、竞价、午间、尾盘、收盘总结和周末消息都会用这套极简格式发到你手机，异常时也会立刻发 [异常] 提醒。",
        ]
    )

    try:
        result = send_email(subject, body, dry_run=args.dry_run)
    except (MailConfigError, MailSendError, ValueError) as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
