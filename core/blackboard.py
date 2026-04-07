from pathlib import Path

_BLACKBOARD_PATH: Path | None = None

_DEFAULT = """\
# Project: (not started)
## Goal
No project loaded.
## Current Phase
planning
## Active Agents
(none)
## Completed Tasks
(none)
## Key Decisions
(none)
## Last Events
(none)
"""


def init(workspace: Path) -> Path:
    global _BLACKBOARD_PATH
    blackboards_dir = workspace / ".aifirm" / "blackboards"
    blackboards_dir.mkdir(parents=True, exist_ok=True)
    _BLACKBOARD_PATH = blackboards_dir / "blackboard.md"
    return _BLACKBOARD_PATH


def _path() -> Path:
    if _BLACKBOARD_PATH is None:
        raise RuntimeError("blackboard.init(workspace) must be called first.")
    return _BLACKBOARD_PATH


def read() -> str:
    p = _path()
    if not p.exists():
        return _DEFAULT
    content = p.read_text().strip()
    return content if content else _DEFAULT


def write(content: str) -> None:
    _path().write_text(content.strip() + "\n")


def reset() -> None:
    write(_DEFAULT)
