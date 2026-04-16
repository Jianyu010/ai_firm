"""
main.py — AI Firm GUI entry point.

Launches a Qt window (via PySide6 + qasync) so the firm runs as a standalone
desktop application instead of inside a terminal.

Install deps:  pip install PySide6 qasync
Bundle as app: pyinstaller aifirm.spec
"""

import asyncio
import os
import sys
from pathlib import Path

# Make project-root imports work regardless of invocation directory
sys.path.insert(0, str(Path(__file__).parent))

from PySide6.QtWidgets import QApplication, QMessageBox
import qasync

from core import blackboard, firm_memory, logger as disk_log, sandbox, resume_state
try:
    from core import knowledge as knowledge_mod
except Exception:
    knowledge_mod = None  # type: ignore
from core.features import (
    mnemonic_os_enabled as get_mnemonic_os_enabled,
    set_mnemonic_os_enabled,
    set_web_fetch_enabled,
    web_fetch_enabled as get_web_fetch_enabled,
)
from core.workspace import scan as scan_workspace
from core.graph import GRAPH
from core.gui import ui, FirmWindow, StartupDialog, APP_STYLE
from core.ollama_client import close as close_ollama, get_ctx_map, update_ctx_map
from core.hardware_survey import ensure_survey, survey_models, SURVEY_PATH
from core.models import init as init_models, get_model, get_concurrency_info, compute_allowed_models
from core.hardware_survey import load_survey as _load_cached_survey


# ── Helpers ───────────────────────────────────────────────────────────────────

def _build_initial_ctx_map() -> dict[str, int]:
    """Build starting ctx map from the cached hardware survey only.

    AI Firm should not show a baked-in model list. If the survey file does not
    exist yet, the startup dialog begins empty and the background survey
    populates it on first run.
    """
    cached = _load_cached_survey()
    if not cached:
        return {}
    return {
        name: info["ctx"]
        for name, info in cached.get("models", {}).items()
        if "ctx" in info
    }


# ── Async firm runner ─────────────────────────────────────────────────────────

def _make_initial_state(task: str, cwd: Path, ws_scan: dict) -> dict:
    return {
        "task":                task,
        "workspace":           str(cwd),
        "workspace_scan":      ws_scan,
        "tier":                "",
        "plan":                "",
        "roles":               [],
        "worker_results":      [],
        "verification_report": [],
        "deliberation":        "",
        "exploration_report":  "",
        "research_report":     "",
        "allowed_models":      [],
        "current_phase":       1,
        "phase_worker_results": [],
        "gate_raw":            "",
        "gate_decision":       "",
        "gate_feedback":       "",
        "revision_count":      0,
        "rejector_plan_count": 0,
        "events":              [f"Task received: {task}"],
        "constitution":        "",
        "obstacle_retry_count": 0,
        "last_obstacle_type":  "",
        # New fields (Workstreams 2 & 5)
        "grand_plan":               "",
        "git_status":               {"initialized": False, "remote": None, "branch": None},
        "git_remote_pending":       False,
        "phase_just_completed":     False,
        "phase_outcome":            "",
        "phase_failure_cause":      "",
        "phase_failure_resolution": "",
        "force_escalation":         False,
        "phase_review_veto_count":  0,
        "chamber_veto_feedback":    "",
        "chamber_prior_veto_feedback": "",
        "run_id":              "",
        "task_key":            "",
        "run_status":          "RUNNING",
        "is_resume":           False,
        "resume_entrypoint":   "manager_plan",
        "resume_summary":      "",
    }


def _build_resume_state(saved: dict, cwd: Path, ws_scan: dict) -> dict:
    base = _make_initial_state(saved.get("task_text", ""), cwd, ws_scan)
    return {
        **base,
        "task": saved.get("task_text", base["task"]),
        "tier": saved.get("tier", base["tier"]),
        "plan": saved.get("plan", ""),
        "worker_results": saved.get("worker_results", []),
        "verification_report": saved.get("verification_report", []),
        "current_phase": saved.get("current_phase", 1),
        "phase_worker_results": saved.get("phase_worker_results", []),
        "gate_feedback": saved.get("gate_feedback", ""),
        "revision_count": saved.get("revision_count", 0),
        "constitution": saved.get("constitution", ""),
        "grand_plan": saved.get("grand_plan", ""),
        "briefing_package": saved.get("briefing_package", {}),
        "phase_outcome": saved.get("phase_outcome", ""),
        "phase_failure_cause": saved.get("phase_failure_cause", ""),
        "phase_failure_resolution": saved.get("phase_failure_resolution", ""),
        "phase_review_veto_count": saved.get("phase_review_veto_count", 0),
        "run_id": saved.get("run_id", ""),
        "task_key": saved.get("task_key", ""),
        "run_status": "RUNNING",
        "is_resume": True,
        "resume_entrypoint": saved.get("resume_entrypoint", "manager_plan"),
        "resume_summary": saved.get("resume_brief", ""),
        "events": [f"Resuming interrupted run {saved.get('run_id', '')}"],
    }


def _log_model_summary(survey: dict) -> None:
    """Emit a formatted model-assignment summary to the event log."""
    models      = survey.get("models", {})
    ram         = survey.get("system_ram_gb", 0)
    conc_info   = get_concurrency_info()
    concurrent  = conc_info.get("concurrent", set())
    allowed     = compute_allowed_models()

    n_conc      = len(concurrent)
    n_demand    = len(allowed) - n_conc

    # ── Header ────────────────────────────────────────────────────────────────
    ui.log_event(
        f"[bold green]Models ready[/bold green]  "
        f"[dim]{len(models)} discovered · {ram:.0f} GB RAM · "
        f"{n_conc} concurrent, {n_demand} on-demand[/dim]"
    )

    # ── Infrastructure role assignments ───────────────────────────────────────
    ui.log_event("[bold cyan]── Infrastructure roles ──[/bold cyan]")

    # Group role labels by the model they share
    _role_labels: list[tuple[str, str]] = [
        ("Manager / Recruiter / Consult / Scenario Explorer / Product Champion",
         get_model("manager")),
        ("Detail Technician / Rejector / Secretary / Researcher",
         get_model("detail_technician")),
        ("Summarizer / Router",
         get_model("summarizer")),
    ]
    # Merge rows that share the same model (happens when only 1-2 models available)
    merged: dict[str, list[str]] = {}
    for label, model in _role_labels:
        merged.setdefault(model, []).append(label)

    for model, labels in merged.items():
        size = models.get(model, {}).get("size_gb", "?")
        param = models.get(model, {}).get("parameter_size", "")
        param_str = f" · {param}" if param else ""
        conc_tag  = " [green][concurrent][/green]" if model in concurrent else " [yellow][on-demand][/yellow]"
        ui.log_event(
            f"  [bold]{model}[/bold]  [dim]{size} GB{param_str}[/dim]{conc_tag}"
        )
        for lbl in labels:
            ui.log_event(f"    [dim]↳ {lbl}[/dim]")

    # ── All available worker models ───────────────────────────────────────────
    if allowed:
        ui.log_event("[bold cyan]── All available models ──[/bold cyan]")
        for m in allowed:
            param = models.get(m["name"], {}).get("parameter_size", "")
            param_str = f" · {param}" if param else ""
            if m.get("concurrent"):
                status = "[green][C][/green]"
                note   = ""
            else:
                status = "[yellow][D][/yellow]"
                note   = "  [dim](on-demand)[/dim]"
            desc = m.get("description", "")
            desc_str = f"  [dim italic]{desc[:60]}[/dim italic]" if desc else ""
            ui.log_event(
                f"  {status} [bold]{m['name']}[/bold]"
                f"  [dim]{m['size_gb']} GB{param_str}[/dim]{note}{desc_str}"
            )
        ui.log_event("[dim]  [C] concurrent  [D] on-demand (brief swap delay)[/dim]")

    # ── Tight-RAM warning ─────────────────────────────────────────────────────
    if conc_info.get("manager_swappable"):
        ui.log_event(
            "[yellow]Warning[/yellow] RAM is tight — Manager will be swapped "
            "out during heavy worker execution"
        )


async def run_firm(
    task: str,
    cwd: Path,
    ctx_overrides: dict[str, int] | None = None,
    prefetched_survey: dict | None = None,
    disabled_models: set[str] | None = None,
    web_fetch_enabled: bool | None = None,
    mnemonic_os_enabled: bool | None = None,
    resume_payload: dict | None = None,
) -> None:
    """
    Conversation loop — runs until the window is closed.

    DIRECT / CONSULT tasks show their answer in the manager panel and wait for
    the next user message.  BUILD tasks run the full pipeline and finish with a
    loud completion (or error) banner before accepting the next message.
    """
    # One-time initialisation
    blackboard.init(cwd)
    disk_log.init(cwd)
    sandbox.init(cwd)
    firm_memory.init(cwd)
    set_web_fetch_enabled(web_fetch_enabled)
    set_mnemonic_os_enabled(mnemonic_os_enabled)
    ws_scan = scan_workspace(cwd)
    ui.start(task)
    ui.set_input_enabled(False)   # disable while first task runs

    _user_ctx = ctx_overrides or {}

    # ── Hardware survey & dynamic model assignment ────────────────────────────
    try:
        if prefetched_survey and prefetched_survey.get("models"):
            # Survey already completed during StartupDialog — use it directly
            survey = prefetched_survey
            ui.log_event(
                "[bold cyan]System[/bold cyan] using model survey from startup scan"
            )
        else:
            if _load_cached_survey():
                ui.log_event(
                    "[bold cyan]System[/bold cyan] loading model survey from cache "
                    "[dim](click Rescan Models to refresh)[/dim]"
                )
            else:
                ui.log_event(
                    "[bold cyan]System[/bold cyan] [bold]scanning available models[/bold] — "
                    "loading each model to measure RAM (one-time, results will be cached)..."
                )
            survey = await ensure_survey(
                ctx_overrides={**get_ctx_map(), **_user_ctx},
                on_progress=lambda msg: ui.log_event(msg),
            )

        init_models(survey, disabled=disabled_models)
        # Sync context-size map so the Ollama client uses measured values
        ctx_map = {name: info["ctx"] for name, info in survey.get("models", {}).items()}
        update_ctx_map(ctx_map)
        update_ctx_map(_user_ctx)   # user spinbox values always win
        _log_model_summary(survey)
        if pending_initial_state is not None and not pending_initial_state.get("allowed_models"):
            pending_initial_state["allowed_models"] = compute_allowed_models()
            loaded_constitution = firm_memory.load_constitution()
            if loaded_constitution and not pending_initial_state.get("constitution"):
                pending_initial_state["constitution"] = loaded_constitution
        if knowledge_mod is not None and getattr(knowledge_mod.kb(), "_ready", False):
            ui.log_event(
                "[cyan]Knowledge Base[/cyan] ChromaDB ready — facts and patterns will be saved"
            )
        else:
            status = ""
            if knowledge_mod is not None:
                try:
                    status = getattr(knowledge_mod.kb(), "_status", "")
                except Exception:
                    status = ""
            ui.log_event(
                "[dim yellow]Knowledge Base[/dim yellow] not ready"
                + (f" — {status}" if status else "")
            )
    except Exception as exc:
        ui.log_event(f"[red]System[/red] survey failed ({exc}), using defaults")

    current_task = task
    pending_initial_state = _build_resume_state(resume_payload, cwd, ws_scan) if resume_payload else None
    skip_blackboard_reset_once = bool(resume_payload)
    if resume_payload:
        current_task = pending_initial_state.get("task", task)
        ui.log_event(
            f"[bold yellow]Resume[/bold yellow] loaded run {resume_payload.get('run_id', '')} "
            f"· phase {resume_payload.get('current_phase', 1)} "
            f"· entrypoint {resume_payload.get('resume_entrypoint', 'manager_plan')}"
        )

    try:
        while True:
            if skip_blackboard_reset_once:
                skip_blackboard_reset_once = False
            else:
                blackboard.reset()

            final_state = None
            state_input = pending_initial_state or _make_initial_state(current_task, cwd, ws_scan)
            pending_initial_state = None
            if not state_input.get("run_id"):
                meta = resume_state.start_run(state_input)
                state_input["run_id"] = meta["run_id"]
                state_input["task_key"] = meta["task_key"]
                state_input["run_status"] = "RUNNING"
            try:
                final_state = await GRAPH.ainvoke(
                    state_input
                )
                tier = final_state.get("tier", "BUILD")

                if tier in ("BUILD", "QUICK"):
                    decision = final_state.get("gate_decision", "COMPLETE")
                    prefix = "QUICK ACTION FINISHED" if tier == "QUICK" else "TASK FINISHED"
                    ui.show_task_complete(
                        f"{prefix}  ·  Gate: {decision}"
                        f"  ·  logs → .aifirm/logs"
                    )
                    _append_results(final_state, cwd)
                # DIRECT / CONSULT: graph already updated the manager panel

            except asyncio.CancelledError:
                resume_state.mark_interrupted(
                    cwd,
                    state_input.get("run_id", ""),
                    "Run interrupted before completion.",
                )
                raise
            except Exception as exc:
                resume_state.mark_interrupted(
                    cwd,
                    state_input.get("run_id", ""),
                    f"Top-level exception: {exc}",
                )
                ui.show_task_complete(f"ERROR: {exc}", is_error=True)

            # Wait for the next message from the input bar
            current_task = await ui.get_user_input()   # enables input bar internally
            ui.set_input_enabled(False)
            if ui._window:
                ui._window.set_header(current_task)
            ui.log_event(f"[bold cyan]New task[/bold cyan] {current_task[:80]}")

    finally:
        await close_ollama()
        ui.stop()


def _append_results(state: dict, cwd: Path) -> None:
    """Log finished worker outputs into the event log (shown after banner clears)."""
    results = state.get("worker_results", [])
    if results:
        ui.log_event(f"─── {len(results)} workers completed ───")
    for r in results:
        ui.log_event(f"[bold]{r['title']}[/bold]  ({r['role_id']})")
        sb = r.get("sandbox", {})
        if sb.get("files_created"):
            ui.log_event(f"  files: {', '.join(sb['files_created'])}")
    ui.log_event(f"Workspace → {cwd}")
    ui.log_event(f"Logs      → {cwd / '.aifirm' / 'logs'}")


# ── Qt application entry point ────────────────────────────────────────────────

async def _startup_and_run() -> None:
    """Async entry point: scan models while StartupDialog is visible."""
    initial_ctx = _build_initial_ctx_map()

    dialog = StartupDialog(
        initial_ctx=initial_ctx,
        initial_web_fetch_enabled=get_web_fetch_enabled(),
        initial_mnemonic_os_enabled=get_mnemonic_os_enabled(),
    )
    dialog._resume_lookup_callback = lambda task, ws: resume_state.find_resumable_run(task, str(ws))
    dialog.show()

    # ── Background survey ────────────────────────────────────────────────────
    prefetched_survey: dict | None = None
    survey_task: asyncio.Task | None = None

    async def _run_dialog_scan(ctx_overrides: dict) -> None:
        """Run a model scan and update the dialog; used for both initial and rescan."""
        nonlocal prefetched_survey
        dialog.set_rescan_enabled(False)
        try:
            result = await survey_models(
                ctx_overrides={**get_ctx_map(), **ctx_overrides},
                on_progress=lambda msg: dialog.set_scan_status(msg),
                on_model_done=lambda name, size_gb, ctx: (
                    dialog.add_model_row(name, ctx),
                    dialog.set_scan_status(
                        f"Measured {name} ({size_gb:.1f} GB)  —  "
                        f"{len(dialog._ctx_spinboxes)} done"
                    ),
                ),
            )
            prefetched_survey = result
            # Push descriptions into already-rendered rows
            for name, info in result.get("models", {}).items():
                if "description" in info:
                    dialog.update_model_description(name, info["description"])
            n = len(result.get("models", {}))
            dialog.set_scan_status(f"Scan complete  ·  {n} model(s) ready")
        except asyncio.CancelledError:
            dialog.set_scan_status("Scan cancelled — will resume on first task")
        except Exception as exc:
            dialog.set_scan_status(f"Scan error: {exc}")
        finally:
            dialog.set_rescan_enabled(True)

    def _trigger_rescan() -> None:
        """Button callback: cancel any running scan and start a fresh one."""
        nonlocal survey_task
        if survey_task and not survey_task.done():
            survey_task.cancel()
        # Clear stale rows and cached survey so removed models don't persist
        dialog.clear_model_rows()
        if SURVEY_PATH.exists():
            SURVEY_PATH.unlink()
        # Use the spinbox values the user has set so context caps are honoured
        survey_task = asyncio.create_task(_run_dialog_scan(dialog.context_lengths))

    dialog._rescan_callback = _trigger_rescan

    cached = _load_cached_survey()
    if cached:
        # Instantly populate any models from cache not already in initial_ctx
        prefetched_survey = cached
        for name, info in sorted(cached["models"].items()):
            dialog.add_model_row(name, info["ctx"], description=info.get("description", ""))
        n = len(cached["models"])
        dialog.set_scan_status(
            f"{n} model(s) loaded from cache  ·  click Rescan Models to refresh"
        )
    else:
        # No cache — scan starts immediately in the background
        dialog.set_scan_status("Scanning models (this runs once and is then cached)…")
        survey_task = asyncio.create_task(_run_dialog_scan(initial_ctx))

    # ── Wait for user to submit ───────────────────────────────────────────────
    accepted = await dialog._accepted_future

    if not accepted:
        if survey_task:
            survey_task.cancel()
            try:
                await survey_task
            except asyncio.CancelledError:
                pass
        QApplication.quit()
        return

    task             = dialog.task
    cwd              = dialog.workspace
    ctx_overrides    = dialog.context_lengths
    disabled_models  = dialog.disabled_models
    web_fetch_enabled = dialog.web_fetch_enabled
    mnemonic_os_enabled = dialog.mnemonic_os_enabled
    resume_payload   = dialog.resume_candidate if dialog.resume_choice == "resume" else None

    if dialog.resume_choice == "fresh" and dialog.resume_candidate:
        resume_state.archive_run(
            cwd,
            dialog.resume_candidate.get("run_id", ""),
            replacement_reason="START_FRESH_REPLACED",
        )

    # Cancel ongoing scan (firm will re-scan if no prefetched result)
    if survey_task and not survey_task.done():
        survey_task.cancel()
        try:
            await survey_task
        except asyncio.CancelledError:
            pass

    # ── Create main window ───────────────────────────────────────────────────
    window = FirmWindow()
    ui._window = window

    await run_firm(
        task, cwd,
        ctx_overrides=ctx_overrides,
        prefetched_survey=prefetched_survey,
        disabled_models=disabled_models,
        web_fetch_enabled=web_fetch_enabled,
        mnemonic_os_enabled=mnemonic_os_enabled,
        resume_payload=resume_payload,
    )
    QApplication.quit()


def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName("AI Firm")
    app.setStyleSheet(APP_STYLE)
    app.setQuitOnLastWindowClosed(False)   # app survives dialog close; we control quit

    # qasync makes the Qt event loop also drive asyncio coroutines
    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)

    with loop:
        loop.run_until_complete(_startup_and_run())

    os._exit(0)   # safety net: ensure clean exit even if connections linger


if __name__ == "__main__":
    # When frozen (PyInstaller), sys.executable points to the app bundle wrapper.
    # Workers call sys.executable -c "code" or sys.executable script.py, which
    # triggers this entry point. Detect that and run the code without starting the GUI.
    if getattr(sys, 'frozen', False) and len(sys.argv) > 1:
        _arg = sys.argv[1]
        if _arg == '-c' and len(sys.argv) > 2:
            exec(sys.argv[2])   # noqa: S102
            sys.exit(0)
        elif _arg.endswith('.py') and os.path.isfile(_arg):
            with open(_arg) as _f:
                exec(_f.read())  # noqa: S102
            sys.exit(0)
    main()
