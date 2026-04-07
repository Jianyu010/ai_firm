import asyncio
import sys
from pathlib import Path

# Make imports work regardless of invocation directory
sys.path.insert(0, str(Path(__file__).parent))

from core import blackboard, logger as disk_log, sandbox
from core.workspace import check_safety, scan as scan_workspace
from core.graph import GRAPH
from core.display import ui


async def run(task: str, cwd: Path) -> None:
    # --- Init all path-dependent modules with CWD ---
    blackboard.init(cwd)
    blackboard.reset()
    disk_log.init(cwd)
    sandbox.init(cwd)

    # --- Scan existing files so Manager can assess scratch vs incremental ---
    ws_scan = scan_workspace(cwd)

    ui.start(task)
    final_state = None

    try:
        initial_state = {
            "task": task,
            "workspace": str(cwd),
            "workspace_scan": ws_scan,
            "plan": "",
            "roles": [],
            "worker_results": [],
            "verification_report": [],
            "deliberation": "",
            "exploration_report": "",
            "research_report": "",
            "allowed_models": [],
            "current_phase": 1,
            "phase_worker_results": [],
            "gate_raw": "",
            "gate_decision": "",
            "gate_feedback": "",
            "revision_count": 0,
            "rejector_plan_count": 0,
            "events": [f"Task received: {task}"],
        }

        final_state = await GRAPH.ainvoke(initial_state)

        decision = final_state.get("gate_decision", "N/A")
        ui.log_event(f"[bold green]COMPLETE[/bold green] — Gate: {decision}  ·  logs → .aifirm/logs")
        await asyncio.sleep(1)

    finally:
        ui.stop()

    if not final_state:
        return

    # --- Print final results ---
    print("\n" + "=" * 60)
    print("  FINAL RESULTS")
    print("=" * 60)

    results = final_state.get("worker_results", [])
    for r in results:
        print(f"\n{'─' * 60}")
        print(f"  {r['title']}  ({r['role_id']})")
        print(f"{'─' * 60}")
        print(r["output"])
        if "sandbox" in r:
            s = r["sandbox"]
            print(f"\n[Sandbox exit: {s['exit_code']}]")
            if s["stdout"]:
                print(f"stdout:\n{s['stdout']}")
            if s["stderr"]:
                print(f"stderr:\n{s['stderr']}")
            if s.get("files_created"):
                print(f"files written: {', '.join(s['files_created'])}")

    print("\n" + "=" * 60)
    print("  BLACKBOARD")
    print("=" * 60)
    print(blackboard.read())
    print(f"\nWorkspace  → {cwd}")
    print(f"Logs       → {cwd / '.aifirm' / 'logs'}")


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: aifirm \"<task description>\"")
        sys.exit(1)

    task = " ".join(sys.argv[1:])
    cwd = Path.cwd().resolve()

    # --- Safety check ---
    safe, reason = check_safety(cwd)
    if not safe:
        print(f"\n[aifirm] Unsafe workspace: {reason}")
        print("Change to a project directory and try again.\n")
        sys.exit(1)

    asyncio.run(run(task, cwd))


if __name__ == "__main__":
    main()
