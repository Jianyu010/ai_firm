"""
core/git_manager.py — Git integration for AI Firm.

All functions are synchronous, using subprocess with cwd=workspace.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

_GITIGNORE_ENTRIES = [
    ".aifirm/knowledge/chroma/",
    ".aifirm/knowledge/*.db",
    ".aifirm/logs/",
    "__pycache__/",
    "*.pyc",
    ".env",
]


def _run(args: list[str], cwd: str) -> tuple[int, str, str]:
    """Run a git command, return (returncode, stdout, stderr)."""
    try:
        result = subprocess.run(
            args,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=30,
        )
        return result.returncode, result.stdout.strip(), result.stderr.strip()
    except Exception as e:
        return 1, "", str(e)


def check_status(workspace: str) -> dict:
    """Return git status dict: {initialized, remote, branch}."""
    rc, _, _ = _run(["git", "rev-parse", "--is-inside-work-tree"], workspace)
    if rc != 0:
        return {"initialized": False, "remote": None, "branch": None}
    _, remote, _ = _run(["git", "remote", "get-url", "origin"], workspace)
    _, branch, _ = _run(["git", "branch", "--show-current"], workspace)
    return {
        "initialized": True,
        "remote": remote or None,
        "branch": branch or None,
    }


def ensure_gitignore(workspace: str) -> None:
    """Append missing entries to .gitignore (creating it if absent)."""
    p = Path(workspace) / ".gitignore"
    existing = p.read_text() if p.exists() else ""
    lines_to_add = [e for e in _GITIGNORE_ENTRIES if e not in existing]
    if lines_to_add:
        with p.open("a") as f:
            if existing and not existing.endswith("\n"):
                f.write("\n")
            f.write("# AI Firm — auto-generated\n")
            for entry in lines_to_add:
                f.write(f"{entry}\n")


def setup_remote(workspace: str, remote_url: str) -> tuple[bool, str]:
    """
    Setup git remote origin. Inits repo if needed, makes initial commit if no commits.
    Returns (success, message).
    """
    ensure_gitignore(workspace)

    # Init if not already a git repo
    status = check_status(workspace)
    if not status["initialized"]:
        rc, _, err = _run(["git", "init"], workspace)
        if rc != 0:
            return False, f"git init failed: {err}"

    # Add or update origin
    _, existing_remote, _ = _run(["git", "remote", "get-url", "origin"], workspace)
    if existing_remote:
        rc, _, err = _run(["git", "remote", "set-url", "origin", remote_url], workspace)
    else:
        rc, _, err = _run(["git", "remote", "add", "origin", remote_url], workspace)
    if rc != 0:
        return False, f"git remote setup failed: {err}"

    # Initial commit if no commits exist
    rc_log, _, _ = _run(["git", "log", "--oneline", "-1"], workspace)
    if rc_log != 0:
        _run(["git", "add", "-A"], workspace)
        rc, _, err = _run(
            ["git", "commit", "-m", "chore: initial firm setup — project onboarded"],
            workspace,
        )
        if rc != 0:
            return False, f"initial commit failed: {err}"

    # Push
    rc, out, err = _run(["git", "push", "-u", "origin", "HEAD"], workspace)
    if rc != 0:
        return False, f"push failed: {err}"
    return True, f"Remote connected and pushed to {remote_url}"


def commit_phase(
    workspace: str,
    phase_num: int,
    phase_name: str,
    summary: str,
    task_slug: str,
) -> tuple[bool, str]:
    """Stage all changes and commit with Conventional Commits format."""
    _run(["git", "add", "-A"], workspace)

    # Check if anything is staged
    rc, diff_stat, _ = _run(["git", "diff", "--cached", "--stat"], workspace)
    if not diff_stat.strip():
        return False, "Nothing to commit"

    subject = phase_name[:72]
    body = (
        f"{summary}\n\n"
        f"AI-Firm-Phase: {phase_num}\n"
        f"AI-Firm-Task: {task_slug}"
    )
    message = f"feat(phase-{phase_num}): {subject}\n\n{body}"
    rc, _, err = _run(["git", "commit", "-m", message], workspace)
    if rc != 0:
        return False, f"commit failed: {err}"

    # Push if remote configured
    status = check_status(workspace)
    if status.get("remote"):
        rc, out, push_err = _run(["git", "push"], workspace)
        if rc != 0:
            return True, f"Committed phase {phase_num} (push failed: {push_err})"
        return True, f"Committed and pushed phase {phase_num}: {subject}"

    return True, f"Committed phase {phase_num}: {subject}"


def commit_task_end(workspace: str, task_slug: str, success: bool) -> None:
    """Stage all and make a final task-end commit."""
    _run(["git", "add", "-A"], workspace)
    rc, diff_stat, _ = _run(["git", "diff", "--cached", "--stat"], workspace)
    if not diff_stat.strip():
        return

    prefix = "chore(task-done)" if success else "fix(task-failed)"
    message = f"{prefix}: {task_slug}"
    rc, _, _ = _run(["git", "commit", "-m", message], workspace)
    if rc != 0:
        return

    status = check_status(workspace)
    if status.get("remote"):
        _run(["git", "push"], workspace)


def get_short_hash(workspace: str) -> str:
    """Return short git hash or empty string on failure."""
    _, out, _ = _run(["git", "rev-parse", "--short", "HEAD"], workspace)
    return out
