"""
Persistent resume state for interrupted AI Firm runs.

Resume data lives under ``<workspace>/.aifirm/resume/``.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any


SCHEMA_VERSION = 1


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def normalize_task(task: str) -> str:
    text = task.replace("\r", "\n")
    text = re.sub(r"\s+", " ", text).strip().lower()
    return text


def task_key(task: str, workspace: str) -> str:
    raw = f"{Path(workspace).resolve()}::{normalize_task(task)}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _resume_root(workspace: str | Path) -> Path:
    return Path(workspace) / ".aifirm" / "resume"


def _archive_root(workspace: str | Path) -> Path:
    return _resume_root(workspace) / "archive"


def _index_path(workspace: str | Path) -> Path:
    return _resume_root(workspace) / "index.json"


def _run_dir(workspace: str | Path, run_id: str) -> Path:
    return _resume_root(workspace) / run_id


def _run_state_path(workspace: str | Path, run_id: str) -> Path:
    return _run_dir(workspace, run_id) / "run_state.json"


def _event_log_path(workspace: str | Path, run_id: str) -> Path:
    return _run_dir(workspace, run_id) / "event_log.jsonl"


def _resume_brief_path(workspace: str | Path, run_id: str) -> Path:
    return _run_dir(workspace, run_id) / "resume_brief.md"


def _phase_ckpt_dir(workspace: str | Path, run_id: str) -> Path:
    return _run_dir(workspace, run_id) / "phase_checkpoints"


def _load_index(workspace: str | Path) -> dict[str, Any]:
    path = _index_path(workspace)
    if not path.exists():
        return {"task_keys": {}}
    try:
        data = json.loads(path.read_text())
        if isinstance(data, dict):
            data.setdefault("task_keys", {})
            return data
    except Exception:
        pass
    return {"task_keys": {}}


def _write_index(workspace: str | Path, data: dict[str, Any]) -> None:
    root = _resume_root(workspace)
    root.mkdir(parents=True, exist_ok=True)
    _index_path(workspace).write_text(json.dumps(data, indent=2))


def _append_event(workspace: str | Path, run_id: str, kind: str, payload: dict[str, Any]) -> None:
    path = _event_log_path(workspace, run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"timestamp": _now(), "kind": kind, **payload}
    with path.open("a") as f:
        f.write(json.dumps(entry) + "\n")


def _result_summary(results: list[dict] | None) -> list[dict]:
    summary: list[dict] = []
    for result in results or []:
        sandbox = result.get("sandbox", {}) or {}
        summary.append(
            {
                "role_id": result.get("role_id", ""),
                "title": result.get("title", ""),
                "model": result.get("model", ""),
                "output_summary": (result.get("output", "") or "")[:500],
                "files_created": list(sandbox.get("files_created", []) or []),
                "error": result.get("_error", ""),
            }
        )
    return summary


def _verification_summary(report: list[dict] | None) -> list[dict]:
    summary: list[dict] = []
    for item in report or []:
        summary.append(
            {
                "file": item.get("file", ""),
                "checks": list(item.get("checks", []) or []),
                "content_summary": (item.get("content", "") or "")[:500],
            }
        )
    return summary


def _artifact_paths(state: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    for key in ("worker_results", "phase_worker_results"):
        for result in state.get(key, []) or []:
            sandbox = result.get("sandbox", {}) or {}
            for rel in sandbox.get("files_created", []) or []:
                if rel not in paths:
                    paths.append(rel)
    return paths


def _phase_notes(workspace: str | Path, run_id: str) -> list[dict]:
    root = _phase_ckpt_dir(workspace, run_id)
    if not root.exists():
        return []
    notes: list[dict] = []
    for path in sorted(root.glob("phase_*.json")):
        try:
            notes.append(json.loads(path.read_text()))
        except Exception:
            continue
    return notes


def _resume_brief(snapshot: dict[str, Any], phase_notes: list[dict] | None = None) -> str:
    notes = phase_notes or []
    completed = [
        f"- Phase {item.get('phase')}: {item.get('summary', item.get('outcome', ''))}"
        for item in notes
        if item.get("outcome") == "SUCCESS"
    ] or ["- (none yet)"]
    artifacts = snapshot.get("produced_artifacts", []) or []
    artifact_lines = [f"- {path}" for path in artifacts[:12]] or ["- (none recorded)"]
    blockers = snapshot.get("gate_feedback") or snapshot.get("phase_failure_cause") or "(none recorded)"
    do_not_redo = (
        "Honor the locked plan and continue from the saved entrypoint. Do not re-explore from scratch."
        if snapshot.get("tier") == "BUILD"
        else "Inspect prior artifacts first. Do not replay prior mutating steps blindly."
    )
    plan_excerpt = (snapshot.get("plan", "") or "").strip()[:1800] or "(plan not yet checkpointed)"
    return (
        "# Resume Brief\n\n"
        f"## Objective\n{snapshot.get('task_text', '(unknown)')}\n\n"
        f"## Locked Plan Summary\n{plan_excerpt}\n\n"
        "## Completed Phases\n" + "\n".join(completed) + "\n\n"
        f"## Current Unfinished Phase\nPhase {snapshot.get('current_phase', 1)}\n\n"
        f"## Latest Gate Feedback / Blockers\n{blockers}\n\n"
        "## Artifacts Already Produced\n" + "\n".join(artifact_lines) + "\n\n"
        f"## Do Not Redo\n{do_not_redo}\n\n"
        "## Interruption\n"
        f"- Reason: {snapshot.get('interruption_reason', '(none recorded)')}\n"
        f"- Last updated: {snapshot.get('last_updated_at', _now())}\n"
        f"- Resume entrypoint: {snapshot.get('resume_entrypoint', 'manager_plan')}\n"
    )


def _base_snapshot(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": state.get("run_id", ""),
        "task_key": state.get("task_key", ""),
        "task_text": state.get("task", ""),
        "workspace": state.get("workspace", ""),
        "status": state.get("run_status", "RUNNING"),
        "tier": state.get("tier", ""),
        "resume_entrypoint": state.get("resume_entrypoint", "manager_plan"),
        "current_node": state.get("resume_entrypoint", "manager_plan"),
        "current_phase": state.get("current_phase", 1),
        "plan": state.get("plan", ""),
        "constitution": state.get("constitution", ""),
        "briefing_package": state.get("briefing_package", {}),
        "grand_plan": state.get("grand_plan", ""),
        "gate_feedback": state.get("gate_feedback", ""),
        "revision_count": state.get("revision_count", 0),
        "phase_review_veto_count": state.get("phase_review_veto_count", 0),
        "phase_outcome": state.get("phase_outcome", ""),
        "phase_failure_cause": state.get("phase_failure_cause", ""),
        "phase_failure_resolution": state.get("phase_failure_resolution", ""),
        "worker_results": _result_summary(state.get("worker_results", [])),
        "phase_worker_results": _result_summary(state.get("phase_worker_results", [])),
        "verification_report": _verification_summary(state.get("verification_report", [])),
        "produced_artifacts": _artifact_paths(state),
        "interruption_reason": state.get("interruption_reason", ""),
        "last_updated_at": _now(),
        "has_checkpoint": bool(state.get("plan") or state.get("worker_results") or state.get("phase_worker_results")),
    }


def start_run(initial_state: dict[str, Any]) -> dict[str, str]:
    workspace = initial_state["workspace"]
    _resume_root(workspace).mkdir(parents=True, exist_ok=True)
    _archive_root(workspace).mkdir(parents=True, exist_ok=True)

    run_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    key = task_key(initial_state["task"], workspace)
    snapshot = _base_snapshot(
        {
            **initial_state,
            "run_id": run_id,
            "task_key": key,
            "run_status": "RUNNING",
            "resume_entrypoint": "manager_plan",
        }
    )
    snapshot["has_checkpoint"] = False

    run_dir = _run_dir(workspace, run_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    _phase_ckpt_dir(workspace, run_id).mkdir(parents=True, exist_ok=True)
    _run_state_path(workspace, run_id).write_text(json.dumps(snapshot, indent=2))
    _resume_brief_path(workspace, run_id).write_text(_resume_brief(snapshot, []))

    index = _load_index(workspace)
    index["task_keys"][key] = {
        "run_id": run_id,
        "task_text": initial_state["task"],
        "status": "RUNNING",
        "last_updated_at": snapshot["last_updated_at"],
        "has_checkpoint": False,
        "resume_entrypoint": "manager_plan",
        "current_phase": 1,
        "tier": initial_state.get("tier", ""),
        "interruption_reason": "",
    }
    _write_index(workspace, index)
    _append_event(workspace, run_id, "RUN_STARTED", {"task_key": key})
    return {"run_id": run_id, "task_key": key}


def load_run(workspace: str | Path, run_id: str) -> dict[str, Any] | None:
    path = _run_state_path(workspace, run_id)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return None


def save_checkpoint(
    state: dict[str, Any],
    resume_entrypoint: str,
    *,
    node_name: str,
    phase_checkpoint: bool = False,
    completed_phase: int | None = None,
    checkpoint_reason: str = "",
) -> None:
    workspace = state["workspace"]
    run_id = state.get("run_id", "")
    if not run_id:
        return

    existing = load_run(workspace, run_id) or {}
    snapshot = {
        **existing,
        **_base_snapshot(
            {
                **state,
                "run_status": "RUNNING",
                "resume_entrypoint": resume_entrypoint,
            }
        ),
        "status": "RUNNING",
        "resume_entrypoint": resume_entrypoint,
        "current_node": node_name,
        "has_checkpoint": True,
    }
    if checkpoint_reason:
        snapshot["checkpoint_reason"] = checkpoint_reason

    phase_notes = _phase_notes(workspace, run_id)
    if phase_checkpoint and completed_phase is not None:
        note = {
            "phase": completed_phase,
            "outcome": state.get("phase_outcome", ""),
            "summary": state.get("resume_summary", "") or state.get("gate_feedback", "")[:240],
            "artifacts": snapshot.get("produced_artifacts", []),
            "timestamp": _now(),
        }
        path = _phase_ckpt_dir(workspace, run_id) / f"phase_{completed_phase}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(note, indent=2))
        phase_notes = _phase_notes(workspace, run_id)

    _run_state_path(workspace, run_id).write_text(json.dumps(snapshot, indent=2))
    _resume_brief_path(workspace, run_id).write_text(_resume_brief(snapshot, phase_notes))

    index = _load_index(workspace)
    index["task_keys"][snapshot["task_key"]] = {
        "run_id": run_id,
        "task_text": snapshot["task_text"],
        "status": snapshot["status"],
        "last_updated_at": snapshot["last_updated_at"],
        "has_checkpoint": True,
        "resume_entrypoint": snapshot["resume_entrypoint"],
        "current_phase": snapshot["current_phase"],
        "tier": snapshot["tier"],
        "interruption_reason": snapshot.get("interruption_reason", ""),
    }
    _write_index(workspace, index)
    _append_event(
        workspace,
        run_id,
        "CHECKPOINT_SAVED",
        {
            "node_name": node_name,
            "resume_entrypoint": resume_entrypoint,
            "phase": snapshot["current_phase"],
            "reason": checkpoint_reason,
        },
    )


def mark_interrupted(workspace: str | Path, run_id: str, reason: str) -> None:
    snapshot = load_run(workspace, run_id)
    if not snapshot:
        return
    snapshot["status"] = "INTERRUPTED"
    snapshot["interruption_reason"] = reason
    snapshot["last_updated_at"] = _now()
    _run_state_path(workspace, run_id).write_text(json.dumps(snapshot, indent=2))
    _resume_brief_path(workspace, run_id).write_text(_resume_brief(snapshot, _phase_notes(workspace, run_id)))

    key = snapshot.get("task_key", "")
    if key:
        index = _load_index(workspace)
        index["task_keys"][key] = {
            "run_id": run_id,
            "task_text": snapshot.get("task_text", ""),
            "status": "INTERRUPTED",
            "last_updated_at": snapshot["last_updated_at"],
            "has_checkpoint": bool(snapshot.get("has_checkpoint")),
            "resume_entrypoint": snapshot.get("resume_entrypoint", "manager_plan"),
            "current_phase": snapshot.get("current_phase", 1),
            "tier": snapshot.get("tier", ""),
            "interruption_reason": reason,
        }
        _write_index(workspace, index)
    _append_event(workspace, run_id, "RUN_INTERRUPTED", {"reason": reason})


def archive_run(workspace: str | Path, run_id: str, *, replacement_reason: str = "") -> None:
    snapshot = load_run(workspace, run_id)
    if snapshot:
        if replacement_reason:
            snapshot["interruption_reason"] = replacement_reason
        snapshot["last_updated_at"] = _now()
        _run_state_path(workspace, run_id).write_text(json.dumps(snapshot, indent=2))
        _append_event(workspace, run_id, "RUN_ARCHIVED", {"reason": replacement_reason})
        key = snapshot.get("task_key", "")
        if key:
            index = _load_index(workspace)
            current = index.get("task_keys", {}).get(key)
            if current and current.get("run_id") == run_id:
                index["task_keys"].pop(key, None)
                _write_index(workspace, index)

    run_dir = _run_dir(workspace, run_id)
    if not run_dir.exists():
        return
    dest = _archive_root(workspace) / run_id
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.move(str(run_dir), str(dest))


def mark_complete(workspace: str | Path, run_id: str, final_state: dict[str, Any]) -> None:
    save_checkpoint(final_state, "cleanup", node_name="summarize", checkpoint_reason="run complete")
    snapshot = load_run(workspace, run_id)
    if snapshot:
        snapshot["status"] = "COMPLETE"
        snapshot["last_updated_at"] = _now()
        _run_state_path(workspace, run_id).write_text(json.dumps(snapshot, indent=2))
    archive_run(workspace, run_id, replacement_reason="COMPLETE")


def mark_failed(workspace: str | Path, run_id: str, final_state: dict[str, Any]) -> None:
    save_checkpoint(
        final_state,
        final_state.get("resume_entrypoint", "manager_plan"),
        node_name="summarize",
        checkpoint_reason="run failed",
    )
    snapshot = load_run(workspace, run_id)
    if snapshot:
        snapshot["status"] = "FAILED"
        snapshot["last_updated_at"] = _now()
        _run_state_path(workspace, run_id).write_text(json.dumps(snapshot, indent=2))
    archive_run(workspace, run_id, replacement_reason="FAILED")


def find_resumable_run(task: str, workspace: str | Path) -> dict[str, Any] | None:
    key = task_key(task, str(workspace))
    index = _load_index(workspace)
    entry = index.get("task_keys", {}).get(key)
    if not entry:
        return None
    if entry.get("status") != "INTERRUPTED" or not entry.get("has_checkpoint"):
        return None
    run_id = entry.get("run_id", "")
    if not run_id:
        return None
    snapshot = load_run(workspace, run_id)
    if not snapshot:
        return None
    brief_path = _resume_brief_path(workspace, run_id)
    snapshot["resume_brief"] = brief_path.read_text() if brief_path.exists() else ""
    return snapshot
