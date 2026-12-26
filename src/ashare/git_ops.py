"""Shared safe Git commit / pull --rebase / push helper with retry and rebase --abort."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from ashare.config import REPO_ROOT


class GitPushError(RuntimeError):
    """Raised when git commit / pull --rebase / push fails after bounded retries."""


def git_commit_and_push(
    *,
    repo_root: Path = REPO_ROOT,
    paths_to_add: list[str],
    commit_msg: str,
    max_retries: int = 3,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Stage paths, commit, then pull --rebase origin main & push with retries and rebase --abort."""
    exec_fn = runner or subprocess.run

    def _run_git(git_args: list[str]) -> subprocess.CompletedProcess[str]:
        return exec_fn(
            ["git", *git_args],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )

    existing_rel = [p for p in paths_to_add if (repo_root / p).exists() or Path(p).exists()]
    if not existing_rel:
        return {"committed": False, "pushed": False, "attempts": 0, "reason": "no_paths"}

    add_res = _run_git(["add", *existing_rel])
    if add_res.returncode != 0:
        raise GitPushError(f"git add 失败: {(add_res.stderr or add_res.stdout).strip()[:200]}")

    diff_res = _run_git(["diff", "--cached", "--quiet"])
    if diff_res.returncode == 0:
        return {"committed": False, "pushed": False, "attempts": 0, "reason": "no_changes"}

    commit_res = _run_git(["commit", "-m", commit_msg])
    if commit_res.returncode != 0:
        raise GitPushError(f"git commit 失败: {(commit_res.stderr or commit_res.stdout).strip()[:200]}")

    last_err = ""
    for attempt in range(1, max_retries + 1):
        pull_res = _run_git(["pull", "--rebase", "origin", "main"])
        if pull_res.returncode != 0:
            last_err = f"git pull --rebase 失败(第{attempt}次): {(pull_res.stderr or pull_res.stdout).strip()[:160]}"
            _run_git(["rebase", "--abort"])
            if attempt < max_retries:
                sleep_fn(1.5 * attempt)
            continue

        push_res = _run_git(["push", "origin", "main"])
        if push_res.returncode == 0:
            return {"committed": True, "pushed": True, "attempts": attempt}

        last_err = f"git push 失败(第{attempt}次): {(push_res.stderr or push_res.stdout).strip()[:160]}"
        if attempt < max_retries:
            sleep_fn(1.5 * attempt)

    raise GitPushError(f"Git 推送重试 {max_retries} 次后仍失败: {last_err}")
