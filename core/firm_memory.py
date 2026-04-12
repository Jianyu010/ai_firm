"""
Firm-wide persistent memory management.

Two storage tiers:
  <project>/database/         — firm-level (shared across all workspaces in this repo)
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

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from core.paths import DATABASE_DIR

try:
    from core import mnemonic_bridge as _mnemo
    _MNEMO_AVAILABLE = True
except ImportError:
    _MNEMO_AVAILABLE = False

_WORKSPACE: Path | None = None

# Project-local firm home — shared across all workspaces
_FIRM_HOME: Path = DATABASE_DIR

# In-memory cache of the current run's constitution
_constitution: str = ""

# Buffer for directives received before task_memory.md is ready
_directive_buffer: list[str] = []


# ---------------------------------------------------------------------------
# Init
# ---------------------------------------------------------------------------

def init(workspace: Path) -> None:
    global _WORKSPACE, _constitution, _directive_buffer
    _WORKSPACE = workspace
    _constitution = ""
    _directive_buffer = []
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
    """Firm-level directory: <project>/database/ — shared across all workspaces."""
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
        (
            d / "history_trend.md",
            (
                "# History Trend\n\n"
                "| Timestamp | Task | Phase | Event Type | Description | Resolution |\n"
                "|-----------|------|-------|------------|-------------|------------|\n"
            ),
        ),
        (
            d / "tool_memory.md",
            "# Tool Memory\n\n",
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
        "## Live User Directives\n"
        "*User thoughts injected during execution. Manager reads at each trigger.*\n\n"
        "## Key Decisions Made\n"
        "(empty at start — Manager appends during run)\n\n"
        "## Phase History\n"
        "*Summarizer appends after each phase*\n\n"
        "## Active Constraints\n"
        f"{constraints or '(none extracted)'}\n\n"
        "## Unresolved Questions\n"
        f"{questions or '(none identified)'}\n\n"
        "## Failure Log\n"
        "*Summarizer appends on failure*\n"
    )
    (_dir() / "task_memory.md").write_text(content)

    # Flush any directives buffered before the file was ready
    buffered = _directive_buffer[:]
    _directive_buffer.clear()
    for directive in buffered:
        inject_user_directive(directive)


def inject_user_directive(text: str) -> None:
    """Append a timestamped [PENDING] bullet under ## Live User Directives."""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    p = _dir() / "task_memory.md"
    if not p.exists():
        _directive_buffer.append(text)
        return
    content = p.read_text()
    header = "## Live User Directives"
    if header not in content:
        _directive_buffer.append(text)
        return
    bullet = f"- [PENDING] [{timestamp}] {text}\n"
    idx = content.index(header) + len(header)
    # Find the end of the header line
    newline_idx = content.index("\n", idx)
    content = content[:newline_idx + 1] + bullet + content[newline_idx + 1:]
    p.write_text(content)


def load_pending_directives() -> str:
    """Return all [PENDING] entries under Live User Directives as a string block."""
    p = _dir() / "task_memory.md"
    if not p.exists():
        return ""
    content = p.read_text()
    header = "## Live User Directives"
    if header not in content:
        return ""
    idx = content.index(header) + len(header)
    # Extract section up to next ##
    rest = content[idx:]
    next_section = re.search(r"\n##\s", rest)
    section = rest[:next_section.start()] if next_section else rest
    pending = [line for line in section.splitlines() if "[PENDING]" in line]
    if not pending:
        return ""
    return "## Pending User Directives\n" + "\n".join(pending)


def mark_directives_processed() -> None:
    """Replace all [PENDING] tags with [PROCESSED: <timestamp>] in task_memory.md."""
    p = _dir() / "task_memory.md"
    if not p.exists():
        return
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    content = p.read_text()
    content = re.sub(r"\[PENDING\]", f"[PROCESSED: {timestamp}]", content)
    p.write_text(content)


def append_key_decision(source: str, text: str) -> None:
    """Append a timestamped bullet under ## Key Decisions Made."""
    p = _dir() / "task_memory.md"
    if not p.exists():
        return

    clean = re.sub(r"\s+", " ", text).strip()
    if not clean:
        return

    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    bullet = f"- [{timestamp}] {source}: {clean}\n"
    content = p.read_text()
    header = "## Key Decisions Made"

    if header not in content:
        content += f"\n{header}\n{bullet}"
        p.write_text(content)
        return

    placeholder = "(empty at start — Manager appends during run)"
    if placeholder in content:
        content = content.replace(placeholder, bullet.rstrip(), 1)
        p.write_text(content)
        return

    idx = content.index(header) + len(header)
    newline_idx = content.index("\n", idx)
    content = content[:newline_idx + 1] + bullet + content[newline_idx + 1:]
    p.write_text(content)


def append_phase_history(
    phase_num: int,
    phase_name: str,
    outcome: str,
    what_was_done: str,
    gate_verdict: str,
    failure_cause: str = "",
    resolution: str = "",
    good_practice: str = "",
) -> None:
    """Append a structured block under ## Phase History."""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    p = _dir() / "task_memory.md"
    if not p.exists():
        return
    lines = [f"\n### Phase {phase_num}: {phase_name} — {outcome} [{timestamp}]"]
    lines.append(f"- **What was done:** {what_was_done}")
    lines.append(f"- **Gate verdict:** {gate_verdict}")
    if outcome == "FAILURE":
        if failure_cause:
            lines.append(f"- **Root cause:** {failure_cause}")
        if resolution:
            lines.append(f"- **Resolution:** {resolution}")
    elif outcome == "SUCCESS" and good_practice:
        lines.append(f"- **Good practice:** {good_practice}")
    block = "\n".join(lines) + "\n"

    content = p.read_text()
    header = "## Phase History"
    if header not in content:
        content += f"\n{header}\n*Summarizer appends after each phase*\n"
    idx = content.index(header) + len(header)
    newline_idx = content.index("\n", idx)
    content = content[:newline_idx + 1] + block + content[newline_idx + 1:]
    p.write_text(content)


def append_failure_log(phase_num: int, cause: str, last_gate_feedback: str) -> None:
    """Append a structured block under ## Failure Log."""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    p = _dir() / "task_memory.md"
    if not p.exists():
        return
    truncated_feedback = last_gate_feedback[:400]
    block = (
        f"\n### Failure — Phase {phase_num} [{timestamp}]\n"
        f"- **Cause:** {cause}\n"
        f"- **Last gate feedback (truncated):**\n```\n{truncated_feedback}\n```\n"
    )
    content = p.read_text()
    header = "## Failure Log"
    if header not in content:
        content += f"\n{header}\n*Summarizer appends on failure*\n"
    idx = content.index(header) + len(header)
    newline_idx = content.index("\n", idx)
    content = content[:newline_idx + 1] + block + content[newline_idx + 1:]
    p.write_text(content)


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
# Grand Plan — stored at task level in <workspace>/.aifirm/grand_plan.md
# ---------------------------------------------------------------------------

def write_grand_plan(
    session_id: str,
    task: str,
    phases_overview: str,
    risks: str,
    done_criteria: str,
    model_name: str,
) -> None:
    """Write grand_plan.md. Call ONLY when the chief model is active."""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    content = (
        f"# Grand Plan — {session_id}\n"
        f"_Created: {timestamp} | Last modified: {timestamp} | Modifications: 0_\n"
        f"_Chief model: {model_name}_\n\n"
        "## Mission\n"
        f"{task}\n\n"
        "## Strategic Phases Overview\n"
        f"{phases_overview}\n\n"
        "## Key Risks and Mitigations\n"
        f"{risks}\n\n"
        "## Definition of Done\n"
        f"{done_criteria}\n\n"
        "## Escalation Log\n"
        "_No escalations yet._\n"
    )
    (_dir() / "grand_plan.md").write_text(content)


def read_grand_plan() -> str:
    """Read and return grand_plan.md content; returns empty string if not found."""
    p = _dir() / "grand_plan.md"
    return p.read_text() if p.exists() else ""


def append_grand_plan_escalation(reason: str, decision: str, model_name: str) -> None:
    """Append to Escalation Log, increment modification count, update timestamp."""
    p = _dir() / "grand_plan.md"
    if not p.exists():
        return
    content = p.read_text()
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # Update modification count and last-modified timestamp
    content = re.sub(
        r"Modifications: (\d+)",
        lambda m: f"Modifications: {int(m.group(1)) + 1}",
        content,
    )
    content = re.sub(
        r"Last modified: [\d\- :]+",
        f"Last modified: {timestamp}",
        content,
    )

    # Append to Escalation Log
    entry = f"\n- [{timestamp}] ({model_name}) **Reason:** {reason} | **Decision:** {decision}\n"
    if "## Escalation Log" in content:
        idx = content.index("## Escalation Log") + len("## Escalation Log")
        newline_idx = content.index("\n", idx)
        content = content[:newline_idx + 1] + entry + content[newline_idx + 1:]
    else:
        content += f"\n## Escalation Log\n{entry}"
    p.write_text(content)


# ---------------------------------------------------------------------------
# History Trend — stored globally in <project>/database/history_trend.md
# ---------------------------------------------------------------------------

_VALID_EVENT_TYPES = {
    "PHASE_SUCCESS", "PHASE_FAILURE", "GATE_LOOP", "TASK_COMPLETE",
    "TASK_FAILED", "DEADLOOP_DETECTED", "ESCALATION",
}


def append_history_trend(
    task: str,
    phase: str,
    event_type: str,
    description: str,
    resolution: str = "",
) -> None:
    """Append one row to database/history_trend.md."""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def _sanitize(s: str) -> str:
        return s.replace("|", "/").replace("\n", " ")

    row = (
        f"| {_sanitize(timestamp)} | {_sanitize(task[:40])} | {_sanitize(phase)} "
        f"| {_sanitize(event_type)} | {_sanitize(description[:80])} | {_sanitize(resolution[:60])} |\n"
    )
    p = _firm_dir() / "history_trend.md"
    with p.open("a") as f:
        f.write(row)


def check_deadloop(task: str, phase: str, event_type: str, threshold: int = 3) -> bool:
    """Return True if the same (task prefix, phase, event_type) appears >= threshold times."""
    p = _firm_dir() / "history_trend.md"
    if not p.exists():
        return False
    task_prefix = task[:20].lower()
    count = 0
    for line in p.read_text().splitlines():
        if not line.startswith("|") or "Timestamp" in line or "---" in line:
            continue
        cols = [c.strip() for c in line.split("|")[1:-1]]
        if len(cols) >= 4:
            if (
                task_prefix in cols[1].lower()
                and cols[2].strip() == phase
                and cols[3].strip() == event_type
            ):
                count += 1
    return count >= threshold


def read_history_trend(n: int = 20) -> str:
    """Return the last n data rows of history_trend.md as a markdown string."""
    p = _firm_dir() / "history_trend.md"
    if not p.exists():
        return ""
    lines = p.read_text().splitlines()
    # Header rows (first 3: title, header, separator)
    header_rows = [l for l in lines[:4] if l.strip()]
    data_rows = [l for l in lines if l.startswith("|") and "Timestamp" not in l and "---" not in l]
    recent = data_rows[-n:] if len(data_rows) > n else data_rows
    if not recent:
        return ""
    return "\n".join(header_rows[:3]) + "\n" + "\n".join(recent)


# ---------------------------------------------------------------------------
# Tool Memory — raw workspace telemetry + distilled global guidance
# ---------------------------------------------------------------------------

def append_tool_event(
    *,
    task: str,
    phase: int,
    role_id: str,
    role_title: str,
    tool: str,
    args: dict,
    result_summary: str,
    success: bool,
    failure_mode: str = "",
    files_created: list[str] | None = None,
    context_note: str = "",
) -> None:
    """Append one raw tool event to <workspace>/.aifirm/tool_usage_log.jsonl."""
    event = {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "task": task,
        "phase": phase,
        "role_id": role_id,
        "role_title": role_title,
        "tool": tool,
        "args": args,
        "result_summary": result_summary[:1500],
        "success": bool(success),
        "failure_mode": failure_mode[:240],
        "files_created": list(files_created or []),
        "context_note": context_note[:240],
    }
    p = _dir() / "tool_usage_log.jsonl"
    with p.open("a") as f:
        f.write(json.dumps(event, ensure_ascii=True) + "\n")


def append_tool_experience(
    *,
    tool: str,
    task_context: str,
    phase: int,
    why_used: str,
    what_happened: str,
    nuance: str,
    next_time_guidance: str,
    what_not_to_do: str,
    tags: list[str],
) -> None:
    """Append one distilled tool experience to database/tool_memory.md."""
    p = _firm_dir() / "tool_memory.md"
    existing = p.read_text() if p.exists() else "# Tool Memory\n\n"
    dedupe_key = f"Tool: {tool}\nNuance: {nuance}\nNext Time: {next_time_guidance}"
    if dedupe_key in existing:
        return

    tag_str = " ".join(f"#{t}" for t in tags) if tags else "#general"
    date_str = datetime.now().strftime("%Y-%m-%d")
    entry = (
        f"\n---\n"
        f"## [{date_str}] Tool: {tool}\n"
        f"Task Context: {task_context[:140]}\n"
        f"Phase: {phase}\n"
        f"Why Used: {why_used[:240]}\n"
        f"What Happened: {what_happened[:300]}\n"
        f"Nuance: {nuance[:260]}\n"
        f"Next Time: {next_time_guidance[:260]}\n"
        f"What Not To Do: {what_not_to_do[:220]}\n"
        f"Tags: {tag_str}\n"
        f"---\n"
    )
    with p.open("a") as f:
        f.write(entry)

    if _MNEMO_AVAILABLE:
        try:
            if _mnemo.is_mnemonic_os_available():
                exp = dict(
                    tool=tool, task_context=task_context, phase=phase, why_used=why_used,
                    what_happened=what_happened, nuance=nuance,
                    next_time_guidance=next_time_guidance, what_not_to_do=what_not_to_do,
                    tags=tags,
                )
                content = _mnemo.format_experience_as_session(exp)
                slug = re.sub(r"[^a-z0-9]+", "-", tool.lower())[:40].strip("-")
                _mnemo.ingest_mnemonic_session(
                    "ai_firm", f"tool-exp-{slug}", content, tags=list(tags) + ["tool-memory"]
                )
        except Exception:
            pass


def _parse_tool_memory_entries() -> list[dict[str, Any]]:
    p = _firm_dir() / "tool_memory.md"
    if not p.exists():
        return []
    content = p.read_text()
    chunks = [
        chunk.strip()
        for chunk in re.split(r"\n---\n", content)
        if chunk.strip() and "Tool:" in chunk
    ]
    entries: list[dict[str, Any]] = []
    for chunk in chunks:
        def _field(name: str) -> str:
            match = re.search(rf"^{re.escape(name)}:\s*(.+)$", chunk, re.MULTILINE)
            return match.group(1).strip() if match else ""

        header_match = re.search(r"^## \[[^\]]+\] Tool:\s*(.+)$", chunk, re.MULTILINE)
        tool_name = header_match.group(1).strip() if header_match else ""

        tags_line = _field("Tags")
        entries.append(
            {
                "tool": tool_name,
                "task_context": _field("Task Context"),
                "phase": _field("Phase"),
                "why_used": _field("Why Used"),
                "what_happened": _field("What Happened"),
                "nuance": _field("Nuance"),
                "next_time": _field("Next Time"),
                "what_not_to_do": _field("What Not To Do"),
                "tags": [t.lstrip("#") for t in tags_line.split() if t.startswith("#")],
                "raw": chunk,
            }
        )
    return entries


def read_relevant_tool_experiences(
    task: str,
    tools: list[str] | None = None,
    role_hint: str = "",
    limit: int = 5,
) -> str:
    """Return a compact prompt-ready block of relevant prior tool experiences."""
    entries = _parse_tool_memory_entries()
    if not entries:
        return ""

    task_words = set(re.findall(r"\b[a-z]{3,}\b", task.lower()))
    hint_words = set(re.findall(r"\b[a-z]{3,}\b", role_hint.lower()))
    tools_set = {t.lower() for t in (tools or [])}
    scored: list[tuple[int, dict[str, Any]]] = []

    for entry in entries:
        score = 0
        tool_name = entry.get("tool", "").lower()
        hay = " ".join(
            [
                entry.get("task_context", ""),
                entry.get("why_used", ""),
                entry.get("what_happened", ""),
                entry.get("nuance", ""),
                entry.get("next_time", ""),
                " ".join(entry.get("tags", [])),
            ]
        ).lower()
        if tools_set and tool_name in tools_set:
            score += 4
        overlap = len(task_words & set(re.findall(r"\b[a-z]{3,}\b", hay)))
        score += min(overlap, 4)
        if hint_words and hint_words & set(re.findall(r"\b[a-z]{3,}\b", hay)):
            score += 2
        if score > 0:
            scored.append((score, entry))

    # Supplement with MnemonicOS hits (optional — degrades gracefully)
    mnemonic_bullets: list[str] = []
    if _MNEMO_AVAILABLE:
        try:
            if _mnemo.is_mnemonic_os_available():
                query = f"{task} {' '.join(tools or [])} {role_hint}".strip()
                hits = _mnemo.query_mnemonic_os(query, top_k=3)
                for hit in hits:
                    t = hit.get("type", "")
                    title = hit.get("title", "")
                    excerpt = hit.get("excerpt", hit.get("summary", ""))
                    if title and t in {"procedure", "incident", "source"}:
                        mnemonic_bullets.append(
                            f"- [MnemonicOS/{t}] {title}: {str(excerpt)[:120]}"
                        )
        except Exception:
            pass

    if not scored and not mnemonic_bullets:
        return ""

    scored.sort(key=lambda item: item[0], reverse=True)
    lines = ["## Relevant past tool experiences"]
    for _, entry in scored[:limit]:
        tool = entry.get("tool", "tool")
        nuance = entry.get("nuance", "")
        next_time = entry.get("next_time", "")
        lines.append(f"- `{tool}`: {nuance or entry.get('what_happened', '')[:120]}")
        if next_time:
            lines.append(f"  Next: {next_time}")
    lines.extend(mnemonic_bullets)
    return "\n".join(lines)


def distill_tool_events(
    events: list[dict[str, Any]],
    task: str,
    phase: int,
    role_id: str,
    role_title: str,
) -> list[dict[str, Any]]:
    """Convert raw tool telemetry into high-signal reusable experience candidates."""
    experiences: list[dict[str, Any]] = []
    if not events:
        return experiences

    tags = sorted(set(_extract_tags(task) + [e.get("tool", "") for e in events if e.get("tool")]))
    task_context = f"{role_title} on task: {task[:100]}"

    for idx, event in enumerate(events):
        tool = event.get("tool", "")
        result = event.get("result_summary", "")
        success = bool(event.get("success", False))
        failure_mode = event.get("failure_mode", "")
        args = event.get("args", {})

        if not success:
            guidance = "Inspect workspace state first and prefer a narrower precursor tool call before retrying."
            avoid = f"Do not repeat the same `{tool}` call unchanged after this failure."
            if tool == "shell" and any(x in result.lower() for x in ("no such file", "not found", "cannot access")):
                guidance = "Use `list_files` or `read_file` first to confirm the target path before invoking `shell`."
                avoid = "Do not assume files or directories exist before checking the workspace."
            elif tool == "run_python" and any(x in result.lower() for x in ("modulenotfounderror", "importerror", "nameerror")):
                guidance = "Use `read_file` and `list_files` before `run_python` to verify imports and module paths."
                avoid = "Do not jump straight to execution when imports or module layout are uncertain."
            experiences.append(
                {
                    "tool": tool,
                    "task_context": task_context,
                    "phase": phase,
                    "why_used": event.get("context_note", "") or f"{role_id} needed {tool} during execution.",
                    "what_happened": result[:260] or failure_mode,
                    "nuance": failure_mode or f"`{tool}` failed in a reusable way.",
                    "next_time_guidance": guidance,
                    "what_not_to_do": avoid,
                    "tags": tags,
                }
            )
            continue

        if tool == "fetch_url" and any(token in result.lower() for token in ("<html", "<script", "</div>", "</html>")):
            experiences.append(
                {
                    "tool": tool,
                    "task_context": task_context,
                    "phase": phase,
                    "why_used": event.get("context_note", "") or f"{role_id} needed external web context.",
                    "what_happened": result[:260],
                    "nuance": "Static fetches can return markup-heavy pages where the useful text is buried in HTML.",
                    "next_time_guidance": "Prefer direct documentation or content pages over generic landing pages and search portals.",
                    "what_not_to_do": "Do not assume `fetch_url` output is clean prose when the target is a JS-heavy or generic HTML page.",
                    "tags": tags,
                }
            )

        if tool == "run_python":
            previous_tools = [e.get("tool", "") for e in events[max(0, idx - 2):idx]]
            if "write_file" in previous_tools:
                experiences.append(
                    {
                        "tool": tool,
                        "task_context": task_context,
                        "phase": phase,
                        "why_used": "A file had just been written and needed verification.",
                        "what_happened": result[:220],
                        "nuance": "`run_python` is a strong immediate verification step after `write_file` for Python deliverables.",
                        "next_time_guidance": "After writing Python code, prefer `run_python` as the first verification tool before broader shell-based checks.",
                        "what_not_to_do": "Do not skip direct execution verification after writing a new Python module.",
                        "tags": tags,
                    }
                )

        if tool == "write_file":
            previous_tools = [e.get("tool", "") for e in events[:idx]]
            if "read_file" in previous_tools:
                experiences.append(
                    {
                        "tool": "read_file+write_file",
                        "task_context": task_context,
                        "phase": phase,
                        "why_used": "The worker inspected existing code before modifying it.",
                        "what_happened": f"`read_file` preceded `write_file`; written files: {', '.join(event.get('files_created', [])) or '(none recorded)'}",
                        "nuance": "Reading existing files before rewriting them is a reusable safe-edit pattern.",
                        "next_time_guidance": "When modifying an existing project, prefer `read_file` before `write_file` so edits stay anchored to real code.",
                        "what_not_to_do": "Do not overwrite existing source blindly without reading it first.",
                        "tags": tags,
                    }
                )

    # Deduplicate by core guidance so repeated signals from one run do not spam memory.
    unique: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for item in experiences:
        key = (
            item.get("tool", ""),
            item.get("nuance", ""),
            item.get("next_time_guidance", ""),
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


# ---------------------------------------------------------------------------
# Firm Memory (cross-run log) — stored globally in database/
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

    if _MNEMO_AVAILABLE:
        try:
            if _mnemo.is_mnemonic_os_available():
                content = _mnemo.format_firm_memory_as_session(task_title, outcome, learnings, tags)
                slug = re.sub(r"[^a-z0-9]+", "-", task_title.lower())[:40].strip("-")
                _mnemo.ingest_mnemonic_session(
                    "ai_firm", f"firm-mem-{slug}", content, tags=list(tags) + ["firm-memory"]
                )
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Pattern Library — stored globally in database/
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

    if _MNEMO_AVAILABLE:
        try:
            if _mnemo.is_mnemonic_os_available():
                session_content = _mnemo.format_pattern_as_session(section, pattern)
                slug = re.sub(r"[^a-z0-9]+", "-", section.lower())[:40].strip("-")
                _mnemo.ingest_mnemonic_session(
                    "ai_firm", f"pattern-{slug}", session_content,
                    tags=["pattern-library", section.lower()[:30]]
                )
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Outcome Boards — stored globally in database/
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

    if _MNEMO_AVAILABLE:
        try:
            if _mnemo.is_mnemonic_os_available():
                session_content = _mnemo.format_board_row_as_session(
                    board, task, phase, what, recovery, tags
                )
                slug = re.sub(r"[^a-z0-9]+", "-", task.lower())[:30].strip("-")
                _mnemo.ingest_mnemonic_session(
                    "ai_firm", f"{board}-{slug}", session_content,
                    tags=[board, "outcome-board"]
                )
        except Exception:
            pass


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
