"""
SSD logging — all artefacts go into <workspace>/.aifirm/logs/
Call init(workspace) once at startup before any other function.
"""

from datetime import datetime
from pathlib import Path

_LOG_ROOT: Path | None = None


def init(workspace: Path) -> Path:
    global _LOG_ROOT
    _LOG_ROOT = workspace / ".aifirm" / "logs"
    _LOG_ROOT.mkdir(parents=True, exist_ok=True)
    return _LOG_ROOT


def _root() -> Path:
    if _LOG_ROOT is None:
        raise RuntimeError("logger.init(workspace) must be called before logging.")
    return _LOG_ROOT


def _ts() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _now_readable() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# Recruitment log
# ---------------------------------------------------------------------------

def log_hire(role_id: str, title: str, model: str) -> None:
    line = f"[{_now_readable()}] HIRED   {role_id:<30} title={title}  model={model}\n"
    (_root() / "recruitment.log").open("a").write(line)


def log_fire(role_id: str, reason: str) -> None:
    line = f"[{_now_readable()}] FIRED   {role_id:<30} reason={reason}\n"
    (_root() / "recruitment.log").open("a").write(line)


def log_complete(role_id: str) -> None:
    line = f"[{_now_readable()}] DONE    {role_id}\n"
    (_root() / "recruitment.log").open("a").write(line)


# ---------------------------------------------------------------------------
# Agent conversation archive
# ---------------------------------------------------------------------------

def save_agent(role: dict, output: str, sandbox_result: dict | None = None) -> Path:
    ts = _ts()
    agent_dir = _root() / "agents" / f"{role['role_id']}_{ts}"
    agent_dir.mkdir(parents=True, exist_ok=True)

    profile = (
        f"# {role['title']}\n"
        f"- **role_id:** {role['role_id']}\n"
        f"- **model:** {role['model']}\n"
        f"- **archived_at:** {_now_readable()}\n\n"
        f"## Backstory\n{role['backstory']}\n\n"
        f"## Task\n{role['task']}\n\n"
        f"## Output Format\n{role['output_format']}\n"
    )
    (agent_dir / "profile.md").write_text(profile)

    convo = f"# Output — {role['title']}\n\n{output}\n"
    if sandbox_result and sandbox_result.get("ran"):
        convo += (
            f"\n## Sandbox Execution\n"
            f"- exit code: {sandbox_result['exit_code']}\n"
            f"- stdout:\n```\n{sandbox_result.get('stdout', '')}\n```\n"
            f"- stderr:\n```\n{sandbox_result.get('stderr', '')}\n```\n"
        )
        if sandbox_result.get("files_created"):
            convo += f"- files written: {', '.join(sandbox_result['files_created'])}\n"
    (agent_dir / "conversation.md").write_text(convo)

    return agent_dir


# ---------------------------------------------------------------------------
# Rejector decisions
# ---------------------------------------------------------------------------

def log_rejector(phase: str, decision: str, feedback: str) -> None:
    """phase: plan | roles | gate"""
    line = f"[{_now_readable()}] REJECTOR/{phase:<5} {decision:<8} {feedback[:120]}\n"
    (_root() / "rejector.log").open("a").write(line)


# ---------------------------------------------------------------------------
# Blackboard snapshots
# ---------------------------------------------------------------------------

def snapshot_blackboard(content: str) -> Path:
    snap_dir = _root() / "blackboard_snapshots"
    snap_dir.mkdir(parents=True, exist_ok=True)
    path = snap_dir / f"{_ts()}.md"
    path.write_text(content)
    return path
