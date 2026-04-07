import ast
import asyncio
from typing import Annotated
import operator
from pathlib import Path

from langgraph.graph import StateGraph, END
from typing_extensions import TypedDict

from agents import manager, recruiter, worker, summarizer as summarizer_agent, rejector, assistant_managers
from agents import secretary as secretary_agent
from agents import scenario_explorer as scenario_explorer_agent
from agents import researcher as researcher_agent
from core import logger as disk_log
from core.display import ui
from core.models import compute_allowed_models
from core.ollama_client import chat, load_prompt


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

class FirmState(TypedDict):
    task: str
    workspace: str          # absolute path — workers write files here
    workspace_scan: dict    # existing file summary for Manager assessment
    plan: str
    roles: list[dict]
    worker_results: Annotated[list[dict], operator.add]
    verification_report: list[dict]   # populated by verify_node before gate
    deliberation: str                 # transcript from assistant managers' chamber
    exploration_report: str           # seed alternatives from Scenario Explorer
    research_report: str              # Product Champion's competitor research
    allowed_models: list[dict]        # models available this session (within RAM budget)
    current_phase: int                # 1-indexed phase currently executing
    phase_worker_results: list[dict]  # worker results for current phase only (replaced each phase)
    gate_raw: str
    gate_decision: str
    gate_feedback: str
    revision_count: int
    rejector_plan_count: int   # plan challenge counter (drives pressure escalation)
    events: Annotated[list[str], operator.add]


# ---------------------------------------------------------------------------
# Nodes
# ---------------------------------------------------------------------------

async def manager_plan_node(state: FirmState) -> dict:
    rev = state.get("revision_count", 0)
    label = f"revision {rev}" if rev > 0 else "initial plan"
    ui.log_event(f"[bold cyan]Manager[/bold cyan] planning ({label})...")

    # Compute allowed models once (on initial plan); revisions reuse existing list
    allowed_models = state.get("allowed_models") or compute_allowed_models(budget_gb=75.0)
    if not state.get("allowed_models"):
        model_names = ", ".join(m["name"] for m in allowed_models)
        ui.log_event(f"[cyan]Models[/cyan] session budget: {model_names}")

    if rev > 0:
        plan = await manager.replan(state["task"], state.get("gate_feedback", ""))
    else:
        plan = await manager.plan(state["task"], state.get("workspace_scan"))

    ui.set_manager(plan, mode="PLANNING")
    ui.log_event(f"[cyan]Manager[/cyan] plan ready")
    return {
        "plan": plan,
        "allowed_models": allowed_models,
        "roles": [],
        "worker_results": [],
        "events": [f"Manager produced plan (revision {rev})"],
    }


async def exploration_node(state: FirmState) -> dict:
    """Scenario Explorer generates 3 alternative design seeds before the chamber opens."""
    ui.log_event("[bold blue]Chamber[/bold blue] — Scenario Explorer seeding alternatives...")
    report = await scenario_explorer_agent.explore(state["task"], state["plan"])
    first_line = report.strip().splitlines()[0][:80] if report.strip() else ""
    ui.log_event(f"[blue]Explorer[/blue] {first_line}")
    return {
        "exploration_report": report,
        "events": ["Scenario Explorer seeded 3 alternative designs"],
    }


async def research_node(state: FirmState) -> dict:
    """
    Product Champion researches competitors and similar products online.
    Runs once before the main deliberation. Research findings are injected into
    every chamber round so agents can argue for concrete differentiators.
    """
    ui.log_event("[bold blue]Chamber[/bold blue] — Product Champion researching competitors...")
    report = await researcher_agent.research(
        state["task"],
        state["plan"],
        scenarios=state.get("exploration_report", ""),
    )
    first_line = report.strip().splitlines()[0][:80] if report.strip() else ""
    ui.log_event(f"[blue]Research[/blue] {first_line}")
    return {
        "research_report": report,
        "events": ["Product Champion completed competitor research"],
    }


async def deliberation_node(state: FirmState) -> dict:
    """
    Product Champion (llama3.3:70b) + Technical Perfectionist (qwen2.5-coder:32b) debate.
    Runs until both output consensus labels in the same round, or max 8 rounds.
    Each non-final round requires proposing a new "what if" alternative.
    Only runs on the initial plan — revisions skip straight to the Rejector.
    """
    ui.log_event("[bold blue]Chamber[/bold blue] — assistant managers convening...")
    ui.set_manager(state["plan"], mode="DELIBERATING")

    async def on_round(round_num: int, speaker: str, text: str) -> None:
        first_line = text.strip().splitlines()[0][:80] if text.strip() else ""
        ui.log_event(f"[blue]Chamber r{round_num}[/blue] [{speaker[:12]}] {first_line}")

    transcript = await assistant_managers.deliberate(
        task=state["task"],
        plan=state["plan"],
        scenarios=state.get("exploration_report", ""),
        research=state.get("research_report", ""),
        on_round=on_round,
    )

    ui.log_event("[blue]Chamber[/blue] consensus reached — Manager refining plan...")
    refined = await manager.refine(
        state["task"],
        state["plan"],
        transcript,
        exploration_report=state.get("exploration_report", ""),
    )
    ui.set_manager(refined, mode="PLANNING")
    ui.log_event("[cyan]Manager[/cyan] plan refined after deliberation")

    return {
        "plan": refined,
        "deliberation": transcript,
        "events": ["Chamber deliberation complete", "Manager refined plan"],
    }


PLAN_CONDENSE_THRESHOLD = 15  # lines above which the plan gets condensed


async def recruiter_spawn_node(state: FirmState) -> dict:
    phase = state.get("current_phase", 1)
    ui.log_event(f"[bold yellow]Recruiter[/bold yellow] assembling team for Phase {phase}...")
    roles = await recruiter.spawn(
        state["plan"],
        phase=phase,
        allowed_models=state.get("allowed_models"),
    )

    for r in roles:
        ui.add_agent(r)

    ui.log_event(f"[yellow]Recruiter[/yellow] spawned {len(roles)} role(s): {', '.join(r['role_id'] for r in roles)}")

    # Condense the plan display now that workers are about to run
    plan = state.get("plan", "")
    mode_label = f"PHASE {phase}"
    if plan and len(plan.splitlines()) > PLAN_CONDENSE_THRESHOLD:
        ui.log_event("[blue]Summarizer[/blue] condensing plan for display...")
        condensed = await summarizer_agent.condense_plan(plan)
        ui.set_manager(condensed, mode=mode_label)
    else:
        ui.set_manager(plan, mode=mode_label)

    return {
        "roles": roles,
        "phase_worker_results": [],   # clear for fresh phase
        "events": [f"Recruiter spawned phase {phase}: {', '.join(r['role_id'] for r in roles)}"],
    }


async def secretary_node(state: FirmState) -> dict:
    """Secretary sharpens role spec wording before workers receive their briefs."""
    roles = state.get("roles", [])
    if not roles:
        return {}
    ui.log_event(f"[bold yellow]Secretary[/bold yellow] clarifying {len(roles)} role spec(s)...")
    clarified = await secretary_agent.clarify(roles)
    ui.log_event(f"[yellow]Secretary[/yellow] role specs sharpened")
    return {"roles": clarified}


def _build_levels(roles: list[dict]) -> list[list[dict]]:
    """
    Topological sort: group roles into execution levels.
    Level 0 = no dependencies. Level N = depends only on levels < N.
    Roles within the same level can run in parallel (across different models).
    """
    completed: set[str] = set()
    remaining = list(roles)
    levels: list[list[dict]] = []

    while remaining:
        ready, still_waiting = [], []
        for r in remaining:
            deps = r.get("receives_from") or []
            if isinstance(deps, str):
                deps = [deps]
            if all(d in completed for d in deps):
                ready.append(r)
            else:
                still_waiting.append(r)

        if not ready:
            # Unresolvable dependency (bad role spec) — run everything left as-is
            levels.append(still_waiting)
            break

        levels.append(ready)
        completed.update(r["role_id"] for r in ready)
        remaining = still_waiting

    return levels


async def _run_role(role: dict, completed_results: dict[str, dict], workspace: str) -> dict:
    """Run one role via the tool-calling agent loop."""
    deps = role.get("receives_from") or []
    if isinstance(deps, str):
        deps = [deps]

    prior = [completed_results[d] for d in deps if d in completed_results]

    if prior:
        dep_names = ", ".join(p["role_id"] for p in prior)
        ui.append_agent(role["role_id"], f"← receiving output from: {dep_names}\n")

    ui.append_agent(role["role_id"], f"Task: {role['task'][:120]}\n")

    # Stream tool calls into the worker's panel as they happen
    async def on_tool_call(name: str, args: dict) -> None:
        if name == "write_file":
            ui.append_agent(role["role_id"], f"→ write_file({args.get('path', '')})")
        elif name == "run_python":
            preview = args.get("code", "")[:60].replace("\n", " ")
            ui.append_agent(role["role_id"], f"→ run_python({preview}...)")
        elif name == "shell":
            ui.append_agent(role["role_id"], f"→ shell({args.get('command', '')[:60]})")
        elif name == "read_file":
            ui.append_agent(role["role_id"], f"→ read_file({args.get('path', '')})")
        elif name == "list_files":
            ui.append_agent(role["role_id"], "→ list_files()")
        elif name == "fetch_url":
            ui.append_agent(role["role_id"], f"→ fetch_url({args.get('url', '')[:70]})")

    result = await worker.execute(role, prior_outputs=prior or None, on_tool_call=on_tool_call)
    result["role_id"] = role["role_id"]

    # Show final summary and file list
    if result.get("output"):
        ui.append_agent(role["role_id"], f"\n{result['output'][:600]}")
    sb = result.get("sandbox", {})
    if sb.get("files_created"):
        ui.append_agent(role["role_id"], f"files: {', '.join(sb['files_created'])}")
        ui.log_event(f"[green]Worker[/green] {role['role_id']} wrote: {', '.join(sb['files_created'])}")

    return result


COMPRESS_THRESHOLD = 20  # events since last compression before Summarizer fires


async def workers_node(state: FirmState) -> dict:
    """
    DAG executor. Roles run level by level (topological order).
    Within each level, roles on different models run in parallel;
    same-model roles serialize naturally through Ollama's queue.
    Summarizer fires only when accumulated events exceed COMPRESS_THRESHOLD.
    """
    roles = state["roles"]
    levels = _build_levels(roles)
    completed_results: dict[str, dict] = {}  # role_id → result
    all_results: list[dict] = []
    pending_events: list[str] = []  # events since last compression

    for level_idx, level in enumerate(levels):
        if len(levels) > 1:
            ui.log_recruiter(f"[dim]Level {level_idx}: {', '.join(r['role_id'] for r in level)}[/dim]")

        # Group by model so cross-model roles run in parallel
        by_model: dict[str, list[dict]] = {}
        for r in level:
            by_model.setdefault(r["model"], []).append(r)

        async def run_model_group(group: list[dict]) -> list[dict]:
            results = []
            for role in group:
                result = await _run_role(role, completed_results, state["workspace"])
                results.append(result)
            return results

        group_results = await asyncio.gather(*[run_model_group(g) for g in by_model.values()])
        level_results = [r for group in group_results for r in group]

        for r in level_results:
            completed_results[r["role_id"]] = r
        all_results.extend(level_results)

        level_events = [f"Worker {r['role_id']} completed" for r in level_results]
        pending_events.extend(level_events)

        # Compress only when accumulated events cross the threshold.
        # Keeps the summarizer idle on short tasks; fires on long multi-level ones.
        for r in level_results:
            ui.log_event(f"[green]Worker[/green] {r['role_id']} completed")

        if len(pending_events) >= COMPRESS_THRESHOLD:
            ui.set_summarizer("Compressing context...")
            ui.log_event("[blue]Summarizer[/blue] compressing context...")
            new_bb = await summarizer_agent.update(
                state.get("events", []) + pending_events,
                silent=True,
            )
            disk_log.snapshot_blackboard(new_bb)
            pending_events.clear()
            ui.set_summarizer("")
            ui.log_event("[blue]Summarizer[/blue] context compressed")

    events = [f"Worker {r['role_id']} completed" for r in all_results]
    return {
        "worker_results": all_results,
        "phase_worker_results": all_results,   # replace with this phase's results
        "events": events,
    }


async def rejector_plan_node(state: FirmState) -> dict:
    """Rejector reviews the Manager's plan before Recruiter spawns roles."""
    count = state.get("rejector_plan_count", 0)
    ui.log_event(f"[bold red]Rejector[/bold red] reviewing plan (challenge #{count + 1})...")

    decision, feedback = await rejector.review_plan(state["task"], state["plan"], challenge_count=count)

    disk_log.log_rejector("plan", decision, feedback)
    ui.log_rejector("plan", decision, feedback)

    return {
        "rejector_plan_count": count + 1 if decision != "APPROVED" else 0,
        "gate_feedback": feedback if decision != "APPROVED" else state.get("gate_feedback", ""),
        "events": [f"Rejector plan: {decision} — {feedback[:60]}"],
    }



def route_rejector_plan(state: FirmState) -> str:
    last_event = state.get("events", [""])[-1]
    if "APPROVED" in last_event:
        return "recruiter_spawn"
    # No hard cap — pressure escalation in the prompt handles convergence
    return "manager_plan_revision"



async def verify_node(state: FirmState) -> dict:
    """
    Read every file workers wrote, run syntax + execution checks, and attach
    results to state so the gate sees actual code instead of worker summaries.
    """
    ws = Path(state["workspace"])
    report: list[dict] = []

    # Collect files written by this phase's workers only
    all_files: list[str] = []
    for r in state.get("phase_worker_results", []):
        all_files.extend(r.get("sandbox", {}).get("files_created", []))

    ui.log_event(f"[bold magenta]Verify[/bold magenta] — checking {len(all_files)} file(s)...")

    for rel in all_files:
        full = ws / rel
        if not full.exists():
            report.append({"file": rel, "content": "", "checks": ["ERROR: file not found on disk"]})
            continue

        content = full.read_text(errors="replace")
        entry: dict = {"file": rel, "content": content[:4000], "checks": []}

        if rel.endswith(".py"):
            # Syntax check
            try:
                ast.parse(content)
                entry["checks"].append("syntax: OK")
            except SyntaxError as e:
                entry["checks"].append(f"syntax ERROR: {e}")

            # Quick execution check — 5s timeout, interactive apps will timeout (that's fine)
            try:
                proc = await asyncio.create_subprocess_exec(
                    "python3", str(full),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=str(ws),
                )
                try:
                    out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=5)
                    out = out_b.decode(errors="replace").strip()
                    err = err_b.decode(errors="replace").strip()
                    entry["checks"].append(f"run: exit {proc.returncode}")
                    if out:
                        entry["checks"].append(f"stdout: {out[:300]}")
                    if err:
                        entry["checks"].append(f"stderr: {err[:300]}")
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.communicate()
                    entry["checks"].append("run: timeout after 5s (likely interactive UI — expected)")
            except Exception as e:
                entry["checks"].append(f"run ERROR: {e}")

        report.append(entry)
        ui.log_event(f"[magenta]Verify[/magenta] {rel}: {' | '.join(entry['checks'])}")

    return {
        "verification_report": report,
        "events": [f"Verified {len(report)} file(s)"],
    }


async def gate_node(state: FirmState) -> dict:
    phase = state.get("current_phase", 1)
    ui.log_event(f"[bold magenta]Gate[/bold magenta] — reviewing Phase {phase} milestone...")
    raw = await manager.review(
        state["plan"],
        state.get("phase_worker_results", []),
        state.get("verification_report", []),
        current_phase=phase,
    )

    decision = "NEEDS_REVISION"
    if "[APPROVED]" in raw:
        decision = "APPROVED"
    elif "[PHASE_COMPLETE]" in raw:
        decision = "PHASE_COMPLETE"
    elif "[FAILED]" in raw:
        decision = "FAILED"

    ui.set_manager(raw, mode="REVIEWING")
    clean = raw.replace("[APPROVED]", "").replace("[PHASE_COMPLETE]", "").replace("[NEEDS_REVISION]", "").replace("[FAILED]", "").strip()
    ui.set_gate(decision, clean[:100])

    return {
        "gate_raw": raw,
        "gate_decision": decision,
        "gate_feedback": raw,
        "events": [f"Gate phase {phase}: {decision}"],
    }


async def phase_review_node(state: FirmState) -> dict:
    """
    Chamber quality gate: both agents review actual artifacts before phase advance
    or final approval. If either flags issues, rework is triggered.
    """
    phase = state.get("current_phase", 1)
    gate = state.get("gate_decision", "")
    label = "final" if gate == "APPROVED" else f"Phase {phase}"
    ui.log_event(f"[bold blue]Chamber review[/bold blue] — checking {label} artifacts...")

    async def on_review(speaker: str, text: str) -> None:
        first = text.strip().splitlines()[0][:80] if text.strip() else ""
        ui.log_event(f"[blue]Review[/blue] [{speaker[:12]}] {first}")

    product_v, tech_v = await assistant_managers.review_phase(
        state["task"],
        state["plan"],
        phase,
        state.get("phase_worker_results", []),
        state.get("verification_report", []),
        on_review=on_review,
    )

    product_ok = "[PHASE_OK]" in product_v
    tech_ok    = "[PHASE_OK]" in tech_v

    if product_ok and tech_ok:
        ui.log_event("[blue]Chamber review[/blue] → both agents satisfied — proceeding")
        return {"events": [f"Chamber review: PHASE_OK ({label})"]}

    issues = []
    if not product_ok:
        issues.append(product_v[:300])
    if not tech_ok:
        issues.append(tech_v[:300])
    combined = " | ".join(issues)
    ui.log_event(f"[blue]Chamber review[/blue] → issues found — rework needed")
    return {
        "gate_feedback": combined,
        "events": [f"Chamber review: PHASE_ISSUES ({label}) — {combined[:80]}"],
    }


def route_phase_review(state: FirmState) -> str:
    last = (state.get("events") or [""])[-1]
    if "PHASE_OK" in last:
        return "cleanup"   # always clean up before advancing or finishing
    return "recruiter_spawn"   # issues → rework current phase


def route_after_cleanup(state: FirmState) -> str:
    """After cleanup, advance phase or head to readme based on original gate decision."""
    gate = state.get("gate_decision", "")
    return "readme" if gate == "APPROVED" else "advance_phase"


async def cleanup_node(state: FirmState) -> dict:
    """
    After a phase passes chamber review, clean up the workspace:
    1. Always remove known Python junk (__pycache__, *.pyc)
    2. Ask a fast model to identify obviously stale source files from revision history
    """
    import glob as glob_mod
    ws = Path(state["workspace"])
    removed: list[str] = []

    # 1. Auto-remove safe junk patterns
    for pattern in ["**/__pycache__", "**/*.pyc", "**/.DS_Store"]:
        for p in ws.glob(pattern):
            try:
                if p.is_dir():
                    import shutil
                    shutil.rmtree(p)
                else:
                    p.unlink()
                removed.append(str(p.relative_to(ws)))
            except Exception:
                pass

    # 2. Ask llama3.1:8b to identify stale revision files
    all_files = [
        str(f.relative_to(ws))
        for f in ws.rglob("*")
        if f.is_file() and ".aifirm" not in str(f)
    ]
    if all_files:
        _CLEANUP_SYSTEM = (
            "You are a workspace cleaner. Given a plan and a list of files, "
            "identify files that look like stale revision artifacts: "
            "files named _v1, _old, _backup, _temp, _draft, or with duplicate "
            "intent (e.g. calculator.py AND calc.py exist — calc.py is stale). "
            "Output ONLY a JSON array of relative paths to delete, e.g. [\"calc.py\"]. "
            "If nothing should be deleted, output []."
        )
        import json as _json
        file_list = "\n".join(f"  {f}" for f in sorted(all_files))
        raw = await chat("llama3.1:8b", _CLEANUP_SYSTEM, [
            {"role": "user", "content": (
                f"## Plan\n{state['plan']}\n\n"
                f"## Current workspace files\n{file_list}\n\n"
                "List stale files to delete."
            )}
        ])
        try:
            # Parse JSON array
            import re as _re
            match = _re.search(r"\[.*?\]", raw, _re.DOTALL)
            if match:
                candidates = _json.loads(match.group())
                for rel in candidates:
                    target = ws / rel
                    if target.exists() and target.is_file() and ".aifirm" not in str(target):
                        target.unlink()
                        removed.append(rel)
        except Exception:
            pass

    if removed:
        ui.log_event(f"[dim]Cleanup[/dim] removed {len(removed)} stale file(s)")
    else:
        ui.log_event(f"[dim]Cleanup[/dim] workspace clean")

    return {"events": [f"Cleanup: removed {len(removed)} file(s)"]}


async def readme_node(state: FirmState) -> dict:
    """Manager writes a thorough README.md after final approval."""
    ui.log_event("[bold cyan]Manager[/bold cyan] writing README...")
    from core import workspace as workspace_module
    ws = Path(state["workspace"])
    # Scan the actual workspace so README reflects what was really built
    fresh_scan = workspace_module.scan(ws)
    readme_content = await manager.write_readme(
        state["task"],
        state["plan"],
        state.get("worker_results", []),
        workspace_scan=fresh_scan,
    )
    readme_path = ws / "README.md"
    readme_path.write_text(readme_content)
    ui.log_event(f"[cyan]Manager[/cyan] README.md written ({len(readme_content)} chars)")
    return {"events": ["README.md written"]}


async def summarize_node(state: FirmState) -> dict:
    # Only close agents still open (current phase); prior phase agents were closed in advance_phase
    for r in state.get("phase_worker_results", []):
        sb = r.get("sandbox")
        status = "DONE" if state.get("gate_decision") in ("APPROVED", "PHASE_COMPLETE") else "REVISION"
        ui.close_agent(r["role_id"], r, r["output"], sb, status=status)

    ui.log_event(f"[bold blue]Summarizer[/bold blue] archiving — run complete")
    ui.set_summarizer("")
    return {"events": ["Run complete"]}


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------

async def advance_phase_node(state: FirmState) -> dict:
    """Close current phase workers and move to the next phase."""
    phase = state.get("current_phase", 1)
    # Close this phase's panels as DONE before next phase starts
    for r in state.get("phase_worker_results", []):
        sb = r.get("sandbox")
        ui.close_agent(r["role_id"], r, r["output"], sb, status="DONE")
    next_phase = phase + 1
    ui.log_event(f"[bold magenta]Phase {phase} complete[/bold magenta] → starting Phase {next_phase}")
    return {
        "current_phase": next_phase,
        "revision_count": 0,          # reset revision budget for new phase
        "verification_report": [],
        "events": [f"Phase {phase} complete, advancing to phase {next_phase}"],
    }


_PIVOT_SYSTEM: str | None = None

async def phase_pivot_node(state: FirmState) -> dict:
    """
    After advancing to a new phase, reflect on what Phase N built and decide whether
    Phase N+1's current plan should adapt based on the concrete evidence.
    """
    global _PIVOT_SYSTEM
    if _PIVOT_SYSTEM is None:
        _PIVOT_SYSTEM = load_prompt("phase_pivot")

    phase = state.get("current_phase", 2)
    prior_phase = phase - 1
    ui.log_event(f"[bold blue]Phase pivot[/bold blue] — reflecting on Phase {prior_phase} output...")

    files_built = []
    for r in state.get("worker_results", []):
        files_built.extend(r.get("sandbox", {}).get("files_created", []))

    checks_summary = " | ".join(
        f"{v['file']}: {', '.join(v['checks'])}"
        for v in state.get("verification_report", [])
    ) or "(no verification data)"

    raw = await chat("llama3.3:70b", _PIVOT_SYSTEM, [
        {
            "role": "user",
            "content": (
                f"## Remaining plan (Phase {phase} onwards)\n{state['plan']}\n\n"
                f"## Phase {prior_phase} built\n{', '.join(files_built) or '(no files recorded)'}\n\n"
                f"## Verification results\n{checks_summary}\n\n"
                f"Should Phase {phase}'s current plan change based on this evidence?"
            ),
        }
    ])

    if "[ADAPT" in raw:
        ui.log_event(f"[blue]Phase pivot[/blue] → adapting Phase {phase} plan")
        return {
            "gate_feedback": raw,
            "events": [f"Phase pivot: adapting Phase {phase} plan"],
        }

    ui.log_event(f"[blue]Phase pivot[/blue] → Phase {phase} plan unchanged")
    return {"events": [f"Phase pivot: Phase {phase} plan unchanged"]}


def route_phase_pivot(state: FirmState) -> str:
    last = (state.get("events") or [""])[-1]
    return "manager_plan_revision" if "adapting" in last else "recruiter_spawn"


REVISION_CAP = 15   # high cap — should converge naturally well before this

def route_gate(state: FirmState) -> str:
    decision = state.get("gate_decision", "NEEDS_REVISION")
    if decision in ("APPROVED", "PHASE_COMPLETE"):
        return "phase_review"   # chamber checks artifacts before advancing or finishing
    elif decision == "FAILED":
        return "recruiter_spawn"
    else:
        if state.get("revision_count", 0) >= REVISION_CAP:
            ui.log_event(f"[red]Revision cap ({REVISION_CAP}) reached — forcing end[/red]")
            return "summarize"
        return "manager_plan"


async def manager_plan_revision_node(state: FirmState) -> dict:
    """Wrapper that increments revision_count before re-planning."""
    new_state = {**state, "revision_count": state.get("revision_count", 0) + 1}
    result = await manager_plan_node(new_state)
    return {"revision_count": new_state["revision_count"], **result}


# ---------------------------------------------------------------------------
# Graph assembly
# ---------------------------------------------------------------------------

def build_graph():
    g = StateGraph(FirmState)

    g.add_node("manager_plan",          manager_plan_node)
    g.add_node("exploration",           exploration_node)
    g.add_node("research",              research_node)
    g.add_node("deliberation",          deliberation_node)
    g.add_node("manager_plan_revision", manager_plan_revision_node)
    g.add_node("rejector_plan",         rejector_plan_node)
    g.add_node("recruiter_spawn",       recruiter_spawn_node)
    g.add_node("secretary",             secretary_node)
    g.add_node("workers",               workers_node)
    g.add_node("verify",                verify_node)
    g.add_node("gate",                  gate_node)
    g.add_node("phase_review",          phase_review_node)
    g.add_node("cleanup",               cleanup_node)
    g.add_node("advance_phase",         advance_phase_node)
    g.add_node("phase_pivot",           phase_pivot_node)
    g.add_node("readme",                readme_node)
    g.add_node("summarize",             summarize_node)

    g.set_entry_point("manager_plan")

    # Initial plan: Manager → Scenario Explorer → Research → Chamber → Rejector
    g.add_edge("manager_plan",  "exploration")
    g.add_edge("exploration",   "research")
    g.add_edge("research",      "deliberation")
    g.add_edge("deliberation",  "rejector_plan")
    g.add_conditional_edges("rejector_plan", route_rejector_plan, {
        "recruiter_spawn":        "recruiter_spawn",
        "manager_plan_revision":  "manager_plan_revision",
    })
    # Revision path bypasses exploration+research+deliberation — straight back to Rejector
    g.add_edge("manager_plan_revision", "rejector_plan")

    # Execution: Recruiter → Secretary → Workers → Verify → Gate → phase_review
    g.add_edge("recruiter_spawn", "secretary")
    g.add_edge("secretary",       "workers")
    g.add_edge("workers",         "verify")
    g.add_edge("verify",          "gate")
    g.add_conditional_edges("gate", route_gate, {
        "phase_review":          "phase_review",   # APPROVED or PHASE_COMPLETE
        "manager_plan":          "manager_plan_revision",
        "recruiter_spawn":       "recruiter_spawn",
        "summarize":             "summarize",       # revision cap hit
    })

    # Chamber review: → [cleanup→advance/readme | recruiter_spawn for rework]
    g.add_conditional_edges("phase_review", route_phase_review, {
        "cleanup":         "cleanup",
        "readme":          "readme",        # APPROVED + both OK (no cleanup needed for final)
        "recruiter_spawn": "recruiter_spawn",
    })
    # After cleanup: advance phase or summarize (based on original gate decision)
    g.add_conditional_edges("cleanup", route_after_cleanup, {
        "advance_phase": "advance_phase",
        "readme":        "readme",
    })

    # Phase transition: advance → pivot → [recruiter_spawn | manager_plan_revision]
    g.add_edge("advance_phase", "phase_pivot")
    g.add_conditional_edges("phase_pivot", route_phase_pivot, {
        "recruiter_spawn":       "recruiter_spawn",
        "manager_plan_revision": "manager_plan_revision",
    })
    g.add_edge("readme",    "summarize")
    g.add_edge("summarize", END)

    return g.compile()


GRAPH = build_graph()
