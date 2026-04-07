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

import qasync
from PySide6.QtWidgets import QApplication, QMessageBox

from core import blackboard, logger as disk_log, sandbox
from core.workspace import scan as scan_workspace
from core.graph import GRAPH
from core.gui import ui, FirmWindow, StartupDialog, APP_STYLE
from core.ollama_client import close as close_ollama


# ── Async firm runner ─────────────────────────────────────────────────────────

async def run_firm(task: str, cwd: Path) -> None:
    """Run the full AI Firm graph inside the qasync event loop."""
    blackboard.init(cwd)
    blackboard.reset()
    disk_log.init(cwd)
    sandbox.init(cwd)

    ws_scan = scan_workspace(cwd)
    ui.start(task)

    final_state = None
    try:
        initial_state = {
            "task":                task,
            "workspace":           str(cwd),
            "workspace_scan":      ws_scan,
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
        }

        final_state = await GRAPH.ainvoke(initial_state)

        decision = final_state.get("gate_decision", "N/A")
        ui.log_event(
            f"[bold green]COMPLETE[/bold green] — Gate: {decision}"
            f"  ·  logs → .aifirm/logs"
        )
        await asyncio.sleep(1)

    except Exception as exc:
        ui.log_event(f"[bold red]ERROR[/bold red] {exc}")
        raise

    finally:
        await close_ollama()
        ui.stop()

    if final_state:
        _append_results(final_state, cwd)


def _append_results(state: dict, cwd: Path) -> None:
    """Summarise finished worker outputs into the event log."""
    results = state.get("worker_results", [])
    ui.log_event(f"─── FINAL RESULTS  ({len(results)} workers) ───")
    for r in results:
        ui.log_event(f"[bold]{r['title']}[/bold]  ({r['role_id']})")
        sb = r.get("sandbox", {})
        if sb.get("files_created"):
            ui.log_event(f"  files: {', '.join(sb['files_created'])}")
    ui.log_event(f"Workspace → {cwd}")
    ui.log_event(f"Logs      → {cwd / '.aifirm' / 'logs'}")


# ── Qt application entry point ────────────────────────────────────────────────

def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName("AI Firm")
    app.setStyleSheet(APP_STYLE)

    # qasync makes the Qt event loop also drive asyncio coroutines
    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)

    # Collect task + workspace before opening the main window
    dialog = StartupDialog()
    if dialog.exec() != StartupDialog.DialogCode.Accepted:
        sys.exit(0)

    task = dialog.task
    cwd  = dialog.workspace

    # Create the main window and inject it into the display singleton
    window = FirmWindow()
    ui._window = window

    # Schedule the firm coroutine; it will start as soon as run_forever() begins
    loop.create_task(run_firm(task, cwd))

    # Run Qt + asyncio together; exits when the user closes the last window
    with loop:
        loop.run_forever()

    os._exit(0)   # safety net: ensure clean exit even if connections linger


if __name__ == "__main__":
    main()
