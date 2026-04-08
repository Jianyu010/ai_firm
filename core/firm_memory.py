"""
Firm-wide persistent memory management.

Two storage tiers:
  ~/.aifirm/                  — firm-level (global, shared across all projects)
    firm_memory.md            — append-only cross-run log
    pattern_library.md        — indexed known patterns
    success_board.md          — structured outcome table (successes)
    failure_board.md          — structured outcome table (failures)

  <workspace>/.aifirm/        — task-level (per-project)
    task_memory.md            — per-task working memory, resets each run
    task_constitution.md      — immutable task contract written at planning time
    archive/                  — archived task_memory files per run
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

_WORKSPACE: Path | None = None

# Global firm home — shared across all workspaces
_FIRM_HOME: Path = Path.home() / ".aifirm"

# In-memory cache of the current run's constitution
_constitution: str = ""


# ---------------------------------------------------------------------------
# Init
# ---------------------------------------------------------------------------

def init(workspace: Path) -> None:
    global _WORKSPACE, _constitution
    _WORKSPACE = workspace
    _constitution = ""
    # Task-level directory (per-project)
    _dir().mkdir(parents=True, exist_ok=True)
    _archive_dir().mkdir(parents=True, exist_ok=True)
    # Firm-level directory (global)
    _firm_dir().mkdir(parents=True, exist_ok=True)
    for p, default in _task_defaults():
        if not p.exists():
            p.write_text(default)
    for p, default in _firm_defaults():
        if not p.exists():
            p.write_text(default)


def _dir() -> Path:
    """Task-level directory: <workspace>/.aifirm/"""
    if _WORKSPACE is None:
        raise RuntimeError("firm_memory.init() must be called before use.")
    return _WORKSPACE / ".aifirm"


def _archive_dir() -> Path:
    return _dir() / "archive"


def _firm_dir() -> Path:
    """Firm-level directory: ~/.aifirm/ — shared across all workspaces."""
    return _FIRM_HOME


def _task_defaults() -> list[tuple[Path, str]]:
    d = _dir()
    return [
        (d / "task_memory.md", ""),
    ]


def _firm_defaults() -> list[tuple[Path, str]]:
    d = _firm_dir()
    return [
        (
            d / "firm_memory.md",
            "# Firm Memory\n\n",
        ),
        (
            d / "pattern_library.md",
            (
                "# Pattern Library\n\n"
                "## PATTERNS: Planning\n\n"
                "## PATTERNS: Code Safety\n\n"
                "## PATTERNS: UI\n\n"
            ),
        ),
        (
            d / "success_board.md",
            (
                "# Success Board\n\n"
                "| Date | Task | Phase | What Worked | Tags |\n"
                "|------|------|-------|-------------|------|\n"
            ),
        ),
        (
            d / "failure_board.md",
            (
                "# Failure Board\n\n"
                "| Date | Task | Phase | What Failed | Recovery | Tags |\n"
                "|------|------|-------|-------------|----------|------|\n"
            ),
        ),
    ]


# ---------------------------------------------------------------------------
# Constitution
# ---------------------------------------------------------------------------

def get_constitution() -> str:
    """Return the current run's constitution (empty string if not yet written)."""
    return _constitution


def write_constitution(session_id: str, task: str, plan: str) -> str:
    """
    Write task_constitution.md once at planning time. Never called again.
    Returns the constitution text and caches it in memory.
    """
    global _constitution

    is_coding = any(
        kw in plan.lower()
        for kw in ("python", "code", "implement", "build", "write", "function", "class", "script", "html", "css", "js")
    )

    not_patterns = [
        "- Environment/import errors are implementation obstacles, not new phases",
        "- Not a documentation exercise — produce functional, working deliverables",
    ]
    if is_coding:
        not_patterns.insert(0, "- Not a research-only task — output must be runnable code")

    constitution = (
        f"# TASK CONSTITUTION — {session_id}\n"
        "_This document is read-only. No agent may modify it._\n\n"
        "## Primary Objective\n"
        f"{task}\n\n"
        "## Definition of Done\n"
        "- [ ] All phases in the plan are complete and verified\n"
        "- [ ] All success criteria defined in the plan are met\n"
        "- [ ] Deliverables are functional and tested\n\n"
        "## Hard Constraints\n"
        "- Do not create phases beyond what is defined in the plan unless the current phase is truly impossible\n"
        "- Do not reframe environment or import errors as scope changes requiring new phases\n"
        "- Stay within the declared project mode and tech stack\n\n"
        "## What This Task Is NOT\n"
        + "\n".join(not_patterns)
        + "\n"
    )

    p = _dir() / "task_constitution.md"
    p.write_text(constitution)
    _constitution = constitution
    return constitution


def load_constitution() -> str:
    """Load constitution from disk (e.g. when resuming a session)."""
    global _constitution
    p = _dir() / "task_constitution.md"
    if p.exists():
        _constitution = p.read_text()
    return _constitution


# ---------------------------------------------------------------------------
# Task Memory
# ---------------------------------------------------------------------------

def write_task_memory(goal: str, phase: int, total_phases: int, constraints: str = "", questions: str = "") -> None:
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    content = (
        "## Task Snapshot\n"
        f"Goal: {goal}\n"
        f"Status: Phase {phase} / {total_phases} | Started: {timestamp}\n\n"
        "## Key Decisions Made\n"
        "(empty at start — Manager appends during run)\n\n"
        "## Active Constraints\n"
        f"{constraints or '(none extracted)'}\n\n"
        "## Unresolved Questions\n"
        f"{questions or '(none identified)'}\n"
    )
    (_dir() / "task_memory.md").write_text(content)


def read_task_memory() -> str:
    p = _dir() / "task_memory.md"
    return p.read_text() if p.exists() else ""


def archive_task_memory(task_slug: str) -> None:
    """Archive task_memory.md to archive/<date>_<slug>.md, then reset it."""
    p = _dir() / "task_memory.md"
    if not p.exists() or not p.read_text().strip():
        return
    date_str = datetime.now().strftime("%Y%m%d")
    slug = re.sub(r"[^a-z0-9]+", "_", task_slug.lower())[:40].strip("_")
    archive_path = _archive_dir() / f"{date_str}_{slug}.md"
    archive_path.write_text(p.read_text())
    p.write_text("")


# ---------------------------------------------------------------------------
# Firm Memory (cross-run log) — stored globally in ~/.aifirm/
# ---------------------------------------------------------------------------

def read_firm_memory(n: int = 10) -> str:
    """Return the last n entries from firm_memory.md."""
    p = _firm_dir() / "firm_memory.md"
    if not p.exists():
        return ""
    content = p.read_text()
    entries = [
        e.strip() for e in re.split(r"\n---\n", content)
        if e.strip() and "Task:" in e
    ]
    recent = entries[-n:] if len(entries) > n else entries
    return "\n---\n".join(recent) if recent else ""


def append_firm_memory(
    task_title: str,
    outcome: str,
    phase_count: int,
    rejector_loop_count: int,
    learnings: list[str],
    tags: list[str],
) -> None:
    date_str = datetime.now().strftime("%Y-%m-%d")
    tags_str = " ".join(f"#{t}" for t in tags) if tags else "#general"
    bullets = "\n".join(f"  - {l}" for l in learnings) if learnings else "  - (no significant decisions recorded)"
    entry = (
        f"\n---\n"
        f"## [{date_str}] Task: {task_title}\n"
        f"Outcome: {outcome} ({phase_count} phase(s), {rejector_loop_count} rejector loop(s))\n"
        f"Key learnings:\n{bullets}\n"
        f"Tags: {tags_str}\n"
        f"---\n"
    )
    p = _firm_dir() / "firm_memory.md"
    with p.open("a") as f:
        f.write(entry)


# ---------------------------------------------------------------------------
# Pattern Library — stored globally in ~/.aifirm/
# ---------------------------------------------------------------------------

def read_relevant_patterns(keywords: list[str]) -> str:
    """Return pattern_library.md lines that match any of the given keywords."""
    p = _firm_dir() / "pattern_library.md"
    if not p.exists():
        return ""
    content = p.read_text()
    lines = [
        line for line in content.splitlines()
        if any(kw.lower() in line.lower() for kw in keywords)
    ]
    return "\n".join(lines) if lines else ""


def append_pattern(section: str, pattern: str) -> None:
    """Append a bullet under the given ## PATTERNS: <section> header."""
    p = _firm_dir() / "pattern_library.md"
    content = p.read_text() if p.exists() else "# Pattern Library\n\n"
    header = f"## PATTERNS: {section}"
    if header in content:
        content = content.replace(header + "\n", header + f"\n- {pattern}\n", 1)
    else:
        content += f"\n{header}\n- {pattern}\n"
    p.write_text(content)


# ---------------------------------------------------------------------------
# Outcome Boards — stored globally in ~/.aifirm/
# ---------------------------------------------------------------------------

def append_board_row(
    board: str,  # "success" or "failure"
    task: str,
    phase: str,
    what: str,
    recovery: str = "",
    tags: str = "",
) -> None:
    date_str = datetime.now().strftime("%Y-%m-%d")
    p = _firm_dir() / f"{board}_board.md"
    if not p.exists():
        return
    row = f"| {date_str} | {task[:40]} | {phase} | {what[:60]} | {recovery[:40]} | {tags} |\n"
    with p.open("a") as f:
        f.write(row)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _task_slug(task: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", task.lower())[:40].strip("_")


def _extract_tags(task: str) -> list[str]:
    """Pull simple keyword tags from a task string."""
    coding_kws = {"python", "code", "build", "implement", "script", "app", "web", "api", "ui", "html", "css", "test"}
    words = set(re.findall(r"\b[a-z]+\b", task.lower()))
    return sorted(words & coding_kws) or ["general"]
