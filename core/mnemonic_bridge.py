from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml


MNEMONICOS_ROOT = Path(os.environ.get("MNEMONICOS_ROOT", Path.home() / "ai_memory"))

_CONFIG_CANDIDATES = [
    MNEMONICOS_ROOT / "config" / "memory.toml",
    MNEMONICOS_ROOT / "config" / "memory.example.toml",
]
MNEMONICOS_CONFIG = next((p for p in _CONFIG_CANDIDATES if p.exists()), _CONFIG_CANDIDATES[-1])


def _find_mnemonicos_python() -> str | None:
    """Return the current Python executable if MnemonicOS src is present."""
    if (MNEMONICOS_ROOT / "src" / "second_brain").exists():
        return sys.executable
    return None


def _build_env() -> dict:
    env = dict(os.environ)
    src_path = str(MNEMONICOS_ROOT / "src")
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_path}:{existing}" if existing else src_path
    return env


def _build_mnemonicos_args(command: str, extra: list[str] | None = None) -> list[str]:
    args = ["-m", "second_brain", "--config", str(MNEMONICOS_CONFIG), command]
    if extra:
        args.extend(extra)
    return args


def _run_mnemonicos(command: str, args: list[str] | None = None) -> str | None:
    python_cmd = _find_mnemonicos_python()
    if not python_cmd or not MNEMONICOS_CONFIG.exists():
        return None

    cmd = [python_cmd] + _build_mnemonicos_args(command, args)
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(MNEMONICOS_ROOT),
            timeout=30,
            check=False,
            env=_build_env(),
        )
        if proc.returncode != 0:
            return None
        return proc.stdout.decode("utf-8", errors="replace").strip()
    except Exception:
        return None


def query_mnemonic_os(
    query: str, top_k: int = 3, query_type_hint: str | None = None
) -> list[dict]:
    """Query MnemonicOS and return a list of hit dicts, or [] when unavailable."""
    args = [query, "--json", "--top-k", str(top_k)]
    if query_type_hint:
        args.extend(["--query-type-hint", query_type_hint])
    raw = _run_mnemonicos("retrieve", args)
    if not raw:
        return []
    try:
        return json.loads(raw).get("hits", [])
    except Exception:
        return []


def ingest_mnemonic_session(
    agent: str,
    slug: str,
    content: str,
    tags: list[str] | None = None,
    source_refs: list[str] | None = None,
) -> bool:
    """Ingest a raw note into MnemonicOS as a session, if the external vault exists."""
    args = ["--agent", agent, "--slug", slug, "--content", content]
    if tags:
        for tag in tags:
            args.extend(["--tag", tag])
    if source_refs:
        for ref in source_refs:
            args.extend(["--source-ref", ref])
    return bool(_run_mnemonicos("ingest-session", args))


def is_mnemonic_os_available() -> bool:
    """Return True if MnemonicOS appears available for optional integration."""
    return _find_mnemonicos_python() is not None and MNEMONICOS_CONFIG.exists()


# ---------------------------------------------------------------------------
# Format functions — convert firm memory entries into MnemonicOS session docs
# ---------------------------------------------------------------------------

def format_experience_as_session(exp: dict[str, Any]) -> str:
    """Convert a distilled tool experience into a MnemonicOS session with memory markers."""
    tool = exp.get("tool", "tool")
    nuance = exp.get("nuance", "")
    next_time = exp.get("next_time_guidance", "")
    what_not = exp.get("what_not_to_do", "")
    tags = list(exp.get("tags", []))
    is_failure = "fail" in nuance.lower() or "error" in nuance.lower()

    if is_failure:
        marker: dict[str, Any] = {
            "type": "incident",
            "title": f"Tool failure: {tool} — {nuance[:80]}",
            "cause": exp.get("what_happened", "")[:200],
            "fix": next_time,
            "confidence": "high",
            "tags": tags + ["tool-failure"],
        }
    else:
        steps = [s for s in [next_time, f"Avoid: {what_not}" if what_not else ""] if s]
        marker = {
            "type": "procedure",
            "title": f"Use {tool}: {nuance[:80]}",
            "steps": steps or [next_time],
            "confidence": "high",
            "tags": tags + ["tool-usage"],
        }

    marker_yaml = yaml.dump({"items": [marker]}, sort_keys=False, allow_unicode=False)
    return (
        f"# AI Firm tool experience: {tool}\n\n"
        f"Nuance: {nuance}\nNext: {next_time}\n\n"
        f"```memory\n{marker_yaml}```\n"
    )


def format_firm_memory_as_session(
    task_title: str, outcome: str, learnings: list[str], tags: list[str]
) -> str:
    """Convert a cross-run firm memory outcome into a MnemonicOS session with memory markers."""
    is_failure = "fail" in outcome.lower() or "reject" in outcome.lower()
    body = " ".join(learnings)

    if is_failure:
        marker: dict[str, Any] = {
            "type": "incident",
            "title": f"Task outcome: {task_title[:80]}",
            "symptom": outcome,
            "fix": body[:300],
            "confidence": "medium",
            "tags": list(tags) + ["firm-memory", "failure"],
        }
    else:
        marker = {
            "type": "concept",
            "title": f"Task outcome: {task_title[:80]}",
            "body": f"{outcome}. {body[:300]}",
            "confidence": "medium",
            "tags": list(tags) + ["firm-memory", "success"],
        }

    marker_yaml = yaml.dump({"items": [marker]}, sort_keys=False, allow_unicode=False)
    bullets = "\n".join(f"- {l}" for l in learnings)
    return (
        f"# AI Firm task outcome: {task_title}\n\n"
        f"Outcome: {outcome}\nLearnings:\n{bullets}\n\n"
        f"```memory\n{marker_yaml}```\n"
    )


def format_pattern_as_session(section: str, pattern: str) -> str:
    """Convert a pattern library entry into a MnemonicOS session with memory markers."""
    marker = {
        "type": "procedure",
        "title": f"Pattern [{section}]: {pattern[:80]}",
        "steps": [pattern],
        "confidence": "high",
        "tags": ["pattern-library", section.lower().replace(" ", "-")],
    }
    marker_yaml = yaml.dump({"items": [marker]}, sort_keys=False, allow_unicode=False)
    return (
        f"# AI Firm pattern: {section}\n\n{pattern}\n\n"
        f"```memory\n{marker_yaml}```\n"
    )


def format_board_row_as_session(
    board: str, task: str, phase: str, what: str, recovery: str, tags_str: str
) -> str:
    """Convert a success/failure board row into a MnemonicOS session with memory markers."""
    tags_list = [t.strip() for t in tags_str.split(",") if t.strip()] + [board]

    if board == "failure":
        marker: dict[str, Any] = {
            "type": "incident",
            "title": f"Failure at phase {phase}: {what[:80]}",
            "symptom": what,
            "fix": recovery,
            "confidence": "high",
            "tags": tags_list,
        }
    else:
        marker = {
            "type": "decision",
            "title": f"Success at phase {phase}: {what[:80]}",
            "body": f"{what}. Recovery/notes: {recovery}",
            "confidence": "high",
            "tags": tags_list,
        }

    marker_yaml = yaml.dump({"items": [marker]}, sort_keys=False, allow_unicode=False)
    return (
        f"# AI Firm {board} board: {task}\n\n"
        f"Phase: {phase}\nWhat: {what}\nRecovery: {recovery}\n\n"
        f"```memory\n{marker_yaml}```\n"
    )


# Kept for backward compatibility — formats raw tool events (not distilled experiences)
def format_tool_event_as_session(event: dict[str, Any]) -> str:
    """Render a raw tool event as a markdown session suitable for MnemonicOS ingestion."""
    return (
        f"# AI Firm tool event\n"
        f"\n"
        f"- task: {event.get('task', '')}\n"
        f"- phase: {event.get('phase', '')}\n"
        f"- role_id: {event.get('role_id', '')}\n"
        f"- role_title: {event.get('role_title', '')}\n"
        f"- tool: {event.get('tool', '')}\n"
        f"- args: {json.dumps(event.get('args', {}), ensure_ascii=False)}\n"
        f"- success: {event.get('success', False)}\n"
        f"- failure_mode: {event.get('failure_mode', '')}\n"
        f"- files_created: {', '.join(event.get('files_created', []) or [])}\n"
        f"- result_summary: {event.get('result_summary', '')[:1200]}\n"
        f"- context_note: {event.get('context_note', '')}\n"
    )
