import ast
import asyncio
import os
import sys
from typing import Annotated
import operator
from pathlib import Path

from langgraph.graph import StateGraph, END
from typing_extensions import TypedDict

from agents import manager, recruiter, worker, summarizer as summarizer_agent, rejector, assistant_managers
from agents import secretary as secretary_agent
from agents import scenario_explorer as scenario_explorer_agent
from agents import researcher as researcher_agent
from agents import router as router_agent
from agents import consult as consult_agent
from core import logger as disk_log
from core import firm_memory
from core import resume_state
try:
    from core import git_manager
except Exception:
    git_manager = None  # type: ignore

try:
    from core import knowledge as knowledge_mod
except Exception:
    knowledge_mod = None  # type: ignore

try:
    from core import mnemonic_bridge as _mnemo_bridge
except Exception:
    _mnemo_bridge = None  # type: ignore
from core.display import ui
from core.models import compute_allowed_models, get_tool_capable, get_model
from core import models as _models_mod
from core.ollama_client import chat, load_prompt, list_installed_models
from core.workspace import initialize_workspace_dirs
from core.features import mnemonic_os_enabled, web_fetch_enabled


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

class FirmState(TypedDict):
    task: str
    workspace: str          # absolute path — workers write files here
    workspace_scan: dict    # existing file summary for Manager assessment
    tier: str               # "DIRECT" | "CONSULT" | "QUICK" | "BUILD" — set by router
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
    # ── Memory & goal backbone ─────────────────────────────────────────────
    constitution: str          # written once at task start, never modified
    obstacle_retry_count: int  # resets per phase, increments on worker failure
    last_obstacle_type: str    # "LOGIC" | "ENVIRONMENT" | "SCOPE"
    # ── Per-worker verify loop ─────────────────────────────────────────────
    per_worker_verify: dict    # role_id → {"passed": bool, "error": str}
    worker_revision_counts: dict  # role_id → number of revise attempts
    # ── Drop & Summon ──────────────────────────────────────────────────────
    briefing_package: dict     # produced by strong model at end of planning
    summon_budget: int         # how many strong-model summons remain
    summons_used: int          # total summons consumed this task
    # ── Grand Plan & Memory ────────────────────────────────────────────────
    grand_plan: str            # content of grand_plan.md; empty if not yet written
    # ── Git ───────────────────────────────────────────────────────────────
    git_status: dict           # keys: initialized, remote, branch
    git_remote_pending: bool   # True when user alerted but no URL yet provided
    # ── Phase lifecycle ───────────────────────────────────────────────────
    phase_just_completed: bool # set by advance_phase_node; cleared by phase_summarize_node
    phase_outcome: str         # "SUCCESS" or "FAILURE"
    phase_failure_cause: str   # populated by gate_node when outcome is FAILED
    phase_failure_resolution: str  # populated by Manager after a phase recovery
    force_escalation: bool     # set by deadloop detection
    # ── Gate 2 (phase_review) veto budget ────────────────────────────────────
    phase_review_veto_count: int      # Gate 2 vetoes on the current phase; reset in advance_phase_node
    chamber_veto_feedback: str        # structured reasoning from latest Gate 2 veto
    chamber_prior_veto_feedback: str  # previous veto's feedback; injected into chamber prompts on veto 2+
    run_id: str
    task_key: str
    run_status: str
    is_resume: bool
    resume_entrypoint: str
    resume_summary: str


# ---------------------------------------------------------------------------
# Nodes
# ---------------------------------------------------------------------------

async def router_node(state: FirmState) -> dict:
    """
    First node in the graph. Classifies the task into DIRECT / CONSULT / QUICK / BUILD.
    DIRECT tasks are answered inline here without entering the planning pipeline.
    """
    if state.get("is_resume") and state.get("tier"):
        tier = state.get("tier", "BUILD")
        ui.log_event(
            f"[bold cyan]Router[/bold cyan] resume dispatch → "
            f"{state.get('resume_entrypoint', 'manager_plan')}"
        )
    else:
        ui.log_event("[bold cyan]Router[/bold cyan] classifying task...")
        tier = await router_agent.classify(state["task"], state.get("workspace_scan", {}))
        ui.log_event(f"[cyan]Router[/cyan] → {tier}")

    if tier == "BUILD":
        ui.set_build_mode(True)

    if tier == "DIRECT":
        answer = await chat(
            get_model("router"),
            "Answer the following question concisely and clearly.",
            [{"role": "user", "content": state["task"]}],
        )
        ui.set_manager(answer, mode="DIRECT ANSWER")
        ui.log_event("[cyan]Direct[/cyan] answer shown — type to continue")

    return {
        "tier": tier,
        "events": [f"Router classified task as {tier}"],
    }


def route_router(state: FirmState) -> str:
    if state.get("is_resume"):
        return state.get("resume_entrypoint", "manager_plan")
    tier = state.get("tier", "BUILD")
    if tier == "DIRECT":
        return "end"
    elif tier == "CONSULT":
        return "consult"
    elif tier == "QUICK":
        return "quick_action"
    return "manager_plan"


async def consult_node(state: FirmState) -> dict:
    """
    Single-pass assessment for CONSULT-tier tasks.
    Shows recommendation in the manager panel; user can reply to continue chatting or
    say 'build it' to escalate — the conversation loop handles that naturally.
    """
    ui.log_event("[bold cyan]Consult[/bold cyan] running single-pass assessment...")
    recommendation = await consult_agent.consult(state["task"], state.get("workspace_scan", {}))
    ui.set_manager(recommendation, mode="CONSULTANT RECOMMENDATION")
    ui.log_event("[cyan]Consult[/cyan] recommendation shown — reply or say 'build it' to proceed")
    return {"tier": "CONSULT", "events": ["Consult: recommendation shown"]}


def route_consult(state: FirmState) -> str:
    return "manager_plan" if state.get("tier") == "BUILD" else "end"


_QUICK_VERIFY_SYSTEM = (
    "You are a lightweight verifier for a one-shot task. "
    "Check whether the worker's self-report is consistent with the observed artifacts. "
    "Output exactly one of:\n"
    "[QUICK_OK] <one sentence confirming the action appears complete>\n"
    "[QUICK_FAIL] <one sentence naming the blocking inconsistency>\n"
    "Do not ask for improvements, polish, or future work."
)


def _ensure_quick_artifacts(workspace: str, task: str, result: dict) -> dict:
    """Ensure QUICK runs leave behind report artifacts for verification and memory."""
    ws = Path(workspace)
    meta_reports = ws / "meta" / "reports"
    meta_jsons = ws / "meta" / "jsons"
    meta_reports.mkdir(parents=True, exist_ok=True)
    meta_jsons.mkdir(parents=True, exist_ok=True)

    report_rel = "meta/reports/quick_action_report.md"
    manifest_rel = "meta/jsons/quick_action_manifest.json"
    report_path = ws / report_rel
    manifest_path = ws / manifest_rel

    sandbox = result.setdefault("sandbox", {})
    files_created = sandbox.setdefault("files_created", [])
    output = result.get("output", "").strip() or "(no worker summary)"
    error = result.get("_error", "")

    if not report_path.exists():
        report_path.write_text(
            "# Quick Action Report\n\n"
            f"## Task\n{task}\n\n"
            f"## Status\n{'FAILED' if error else 'COMPLETED'}\n\n"
            "## Worker Summary\n"
            f"{output[:4000]}\n\n"
            "## Worker Error\n"
            f"{error or '(none)'}\n"
        )
    if report_rel not in files_created:
        files_created.append(report_rel)

    if not manifest_path.exists():
        import json as _json

        manifest = {
            "task": task,
            "status": "FAILED" if error else "COMPLETED",
            "artifact_files": sorted(files_created),
            "worker_summary": output[:1000],
            "worker_error": error,
        }
        manifest_path.write_text(_json.dumps(manifest, indent=2))
    if manifest_rel not in files_created:
        files_created.append(manifest_rel)

    return result


async def quick_action_node(state: FirmState) -> dict:
    """
    QUICK tier: single-worker execution for self-contained operational tasks.
    Skips planning, chamber review, and multi-phase orchestration.
    """
    import uuid

    ui.log_event("[bold green]Quick Action[/bold green] running direct execution...")
    ui.set_build_mode(False)
    ui.set_manager("Running quick action worker...", mode="QUICK ACTION")

    initialize_workspace_dirs(state["workspace"])
    if state.get("is_resume") and firm_memory.read_task_memory().strip():
        constitution = firm_memory.load_constitution()
        firm_memory.append_key_decision(
            "Resume",
            "Resuming interrupted QUICK action from saved context and artifacts.",
        )
    else:
        session_id = uuid.uuid4().hex[:8].upper()
        constitution = firm_memory.write_constitution(session_id, state["task"], state["task"])
        firm_memory.write_task_memory(goal=state["task"], phase=1, total_phases=1)
        firm_memory.append_key_decision(
            "Router",
            "Task classified as QUICK — using direct single-worker execution.",
        )

    role = {
        "role_id": "quick_worker",
        "title": "Quick Action Worker",
        "backstory": (
            "You are a fast, pragmatic operations engineer. "
            "You complete one-shot tasks directly, keep changes minimal, and leave behind "
            "clear artifacts describing what was done."
        ),
        "model": get_model("detail_technician"),
        "task": (
            f"{state['task']}\n\n"
            "Treat this as a one-shot operational task, not a multi-phase project. "
            "Use the smallest workable sequence of tool calls. "
            "If code is useful, write and run it. "
            "Always write `meta/reports/quick_action_report.md` summarizing exactly what you changed. "
            "If you mutate existing files or folders, also write "
            "`meta/jsons/quick_action_manifest.json` listing the affected paths and actions taken."
            + (
                f"\n\n## Resume Context\n{state.get('resume_summary', '')}\n"
                "Inspect prior artifacts before acting. Do not blindly replay prior mutations."
                if state.get("is_resume") and state.get("resume_summary")
                else ""
            )
        ),
        "output_format": (
            "Complete the task fully. Write `meta/reports/quick_action_report.md`. "
            "For mutating actions, also write `meta/jsons/quick_action_manifest.json`. "
            "Respond with a concise summary of the completed action."
        ),
        "receives_from": [],
    }

    ui.add_agent(role)
    result = await _run_role_safe(role, {}, state["workspace"])
    result = _ensure_quick_artifacts(state["workspace"], state["task"], result)
    resume_state.save_checkpoint(
        {**state, "phase_worker_results": [result], "worker_results": [result], "tier": "QUICK"},
        "quick_action",
        node_name="quick_action",
        checkpoint_reason="quick action worker completed",
    )
    ui.set_manager(result.get("output", "(no output)")[:2000], mode="QUICK ACTION")

    if result.get("_error"):
        firm_memory.append_key_decision(
            "Quick Worker",
            f"Execution raised an error: {result.get('_error', '')[:240]}",
        )
    else:
        firm_memory.append_key_decision(
            "Quick Worker",
            result.get("output", "(no output)")[:240],
        )

    return {
        "tier": "QUICK",
        "constitution": constitution,
        "worker_results": [result],
        "phase_worker_results": [result],
        "current_phase": 1,
        "events": ["Quick action worker completed"],
    }


async def quick_verify_node(state: FirmState) -> dict:
    """
    Signal-only verification for QUICK tasks.
    Checks tracked artifacts without replaying the mutating action.
    """
    ws = Path(state["workspace"])
    results = state.get("phase_worker_results", [])
    report: list[dict] = []
    blocking_issues: list[str] = []

    ui.log_event("[bold green]Quick Verify[/bold green] checking quick action artifacts...")

    if not results:
        blocking_issues.append("No quick worker result was produced.")
    else:
        result = results[0]
        worker_error = result.get("_error", "")
        files = result.get("sandbox", {}).get("files_created", [])

        if worker_error:
            blocking_issues.append(f"Worker reported an error: {worker_error[:240]}")

        for rel in files:
            full = ws / rel
            entry = {"file": rel, "content": "", "checks": []}

            if not full.exists():
                entry["checks"].append("missing: expected artifact not found")
                blocking_issues.append(f"Artifact missing on disk: {rel}")
                report.append(entry)
                continue

            content = full.read_text(errors="replace")
            entry["content"] = content[:4000]
            entry["checks"].append("exists: OK")

            if rel.endswith(".py"):
                try:
                    ast.parse(content)
                    entry["checks"].append("syntax: OK")
                except SyntaxError as exc:
                    entry["checks"].append(f"syntax ERROR: {exc}")
                    blocking_issues.append(f"Syntax error in {rel}: {exc}")

            report.append(entry)
            ui.log_event(f"[green]Quick Verify[/green] {rel}: {' | '.join(entry['checks'])}")

        worker_output = result.get("output", "")
        files_summary = ", ".join(files) if files else "(no tracked files)"
        checks_summary = "\n".join(
            f"- {item['file']}: {' | '.join(item['checks'])}" for item in report
        ) or "(no artifact checks)"
        llm_raw = await chat(
            get_model("summarizer"),
            _QUICK_VERIFY_SYSTEM,
            [{
                "role": "user",
                "content": (
                    f"## Task\n{state['task']}\n\n"
                    f"## Worker Output\n{worker_output[:2000]}\n\n"
                    f"## Tracked Artifacts\n{files_summary}\n\n"
                    f"## Artifact Checks\n{checks_summary}\n\n"
                    "Is the worker's self-report consistent with the observed artifacts?"
                ),
            }],
        )

        llm_text = llm_raw.strip()
        if not worker_error and not llm_text.startswith("[QUICK_OK]"):
            blocking_issues.append(llm_text.replace("[QUICK_FAIL]", "").strip() or "LLM consistency check failed")

    if blocking_issues:
        detail = "; ".join(blocking_issues)[:400]
        ui.set_gate("FAILED", detail[:100])
        ui.log_event(f"[red]Quick Verify[/red] FAILED — {detail[:140]}")
        firm_memory.append_key_decision("Quick Verify", f"FAILED: {detail}")
        return {
            "verification_report": report,
            "gate_decision": "FAILED",
            "gate_feedback": detail,
            "phase_outcome": "FAILURE",
            "phase_failure_cause": detail,
            "events": [f"Quick verify failed: {detail[:80]}"],
        }

    ui.set_gate("APPROVED", "Quick action verified")
    ui.log_event("[green]Quick Verify[/green] APPROVED")
    firm_memory.append_key_decision("Quick Verify", "Quick action artifacts passed signal-only verification.")
    resume_state.save_checkpoint(
        {
            **state,
            "phase_outcome": "SUCCESS",
            "gate_decision": "APPROVED",
            "resume_summary": "Quick action artifacts verified successfully.",
        },
        "quick_action",
        node_name="quick_verify",
        checkpoint_reason="quick verify passed",
    )
    return {
        "verification_report": report,
        "gate_decision": "APPROVED",
        "gate_feedback": "Quick action verified",
        "phase_outcome": "SUCCESS",
        "phase_failure_cause": "",
        "events": ["Quick verify approved"],
    }


async def quick_phase_summarize_node(state: FirmState) -> dict:
    """QUICK-specific wrapper around phase summarization without phase-transition routing."""
    return await phase_summarize_node(state)


def _infer_relevant_tools(text: str) -> list[str]:
    lo = text.lower()
    tools: list[str] = []
    if any(k in lo for k in ("python", "module", "script", "import", "syntax", "verify", "test")):
        tools.extend(["write_file", "run_python", "read_file"])
    if any(k in lo for k in ("edit", "modify", "existing file", "patch", "refactor")):
        tools.extend(["read_file", "write_file"])
    if any(k in lo for k in ("folder", "directory", "rename", "move", "copy", "command", "shell", "install")):
        tools.extend(["list_files", "shell"])
    if any(k in lo for k in ("research", "docs", "documentation", "url", "website", "web", "competitor")):
        tools.append("fetch_url")
    ordered: list[str] = []
    for tool in tools:
        if tool not in ordered:
            ordered.append(tool)
    return ordered


async def manager_plan_node(state: FirmState) -> dict:
    rev = state.get("revision_count", 0)
    label = f"revision {rev}" if rev > 0 else "initial plan"
    ui.log_event(f"[bold cyan]Manager[/bold cyan] planning ({label})...")

    # Compute allowed models once (on initial plan); revisions reuse existing list
    if not state.get("allowed_models"):
        allowed_models = compute_allowed_models()
        # Filter to only models actually installed — avoids mid-run 404 errors
        installed = await list_installed_models()
        if installed:
            allowed_models = [m for m in allowed_models if m["name"] in installed]
        concurrent = [m["name"] for m in allowed_models if m.get("concurrent")]
        on_demand  = [m["name"] for m in allowed_models if not m.get("concurrent")]
        ui.log_event(f"[cyan]Models[/cyan] concurrent: {', '.join(concurrent)}")
        if on_demand:
            ui.log_event(f"[cyan]Models[/cyan] on-demand: {', '.join(on_demand)}")
    else:
        allowed_models = state["allowed_models"]

    # Build firm memory context to inject into the initial plan
    firm_context = ""
    if rev == 0:
        recent = firm_memory.read_firm_memory(n=10)
        if recent:
            firm_context = f"\n## Prior Run Learnings (firm memory)\n{recent}\n"
        history = firm_memory.read_history_trend(20)
        if history:
            firm_context += f"\n## History Trend (last 20 events)\n{history}\n"
        tool_experience = firm_memory.read_relevant_tool_experiences(
            state["task"],
            tools=_infer_relevant_tools(state["task"]),
            limit=5,
        )
        if tool_experience:
            firm_context += f"\n{tool_experience}\n"
        # Broader context from MnemonicOS: decisions, concepts, incidents across all AI agents
        if _mnemo_bridge is not None and mnemonic_os_enabled():
            try:
                if _mnemo_bridge.is_mnemonic_os_available():
                    hits = _mnemo_bridge.query_mnemonic_os(state["task"], top_k=4)
                    if hits:
                        ctx_lines = ["## Broader Context (MnemonicOS)"]
                        for hit in hits:
                            t = hit.get("type", "note")
                            title = hit.get("title", "")
                            excerpt = hit.get("excerpt", hit.get("summary", ""))
                            ctx_lines.append(f"- [{t}] {title}: {str(excerpt)[:160]}")
                        firm_context += "\n" + "\n".join(ctx_lines) + "\n"
            except Exception:
                pass
        if knowledge_mod is not None:
            kb_context = knowledge_mod.kb().format_for_prompt(
                state["task"],
                firm_memory._extract_tags(state["task"]),
                max_tokens=800,
            )
            if kb_context:
                firm_context += f"\n{kb_context}\n"

    # Inject grand plan for non-chief models
    grand_plan = state.get("grand_plan", "")
    if grand_plan and rev == 0:
        firm_context += f"\n## Grand Plan (read-only)\n{grand_plan}\n"
    if state.get("is_resume") and state.get("resume_summary"):
        firm_context += (
            "\n## Resume Context — Continue The Existing Locked Plan\n"
            "This task is being resumed after interruption. "
            "Honor the existing locked plan unless this resume context proves it invalid. "
            "Do not restart task exploration from scratch.\n\n"
            f"{state.get('resume_summary', '')}\n"
        )

    if rev > 0:
        plan = await manager.replan(
            state["task"],
            state.get("gate_feedback", ""),
            chamber_feedback=state.get("chamber_veto_feedback", ""),
        )
    else:
        plan = await manager.plan(state["task"], state.get("workspace_scan"), firm_context=firm_context)

    ui.set_manager(plan, mode="PLANNING")
    ui.log_event(f"[cyan]Manager[/cyan] plan ready")

    updates: dict = {
        "plan": plan,
        "allowed_models": allowed_models,
        "roles": [],
        "worker_results": [],
        "events": [f"Manager produced plan (revision {rev})"],
    }

    # Initialise Drop & Summon fields on first plan only
    if rev == 0 and not state.get("briefing_package"):
        updates["briefing_package"] = {}
        updates["summon_budget"] = 0
        updates["summons_used"] = 0

    # On initial plan: write task_memory.md and constitution
    if rev == 0:
        import uuid
        session_id = uuid.uuid4().hex[:8].upper()

        # Workstream 1: Initialize workspace directories
        initialize_workspace_dirs(state["workspace"])
        ui.log_event("[cyan]Workspace[/cyan] meta/ directories created")

        constitution = firm_memory.write_constitution(session_id, state["task"], plan)
        ui.log_event("[cyan]Memory[/cyan] task constitution written")

        # Estimate phase count from plan
        phase_count = plan.count("### Phase") or plan.count("## Phase") or 1
        firm_memory.write_task_memory(
            goal=state["task"],
            phase=1,
            total_phases=phase_count,
        )
        ui.log_event("[cyan]Memory[/cyan] task_memory.md initialised")
        firm_memory.append_key_decision(
            "Manager",
            f"Initial plan created with {phase_count} phase(s).",
        )
        import re as _plan_re
        phase_names = _plan_re.findall(r"#{1,3} Phase \d+:?\s*([^\n]+)", plan)
        for name in phase_names[:6]:
            firm_memory.append_key_decision("Manager", f"Phase planned: {name}")
        updates["constitution"] = constitution

        # Workstream 2B: Write grand plan if chief model is active
        _chief = _models_mod.CHIEF_MODEL_NAME
        if _chief and get_model("manager") == _chief:
            import re as _re
            phases_lines = _re.findall(r"#{1,3} Phase \d+[^\n]*", plan)
            phases_overview = "\n".join(phases_lines) or "(see plan)"
            firm_memory.write_grand_plan(
                session_id=session_id,
                task=state["task"],
                phases_overview=phases_overview,
                risks="(to be identified during execution)",
                done_criteria="All phases complete and verified",
                model_name=_chief,
            )
            updates["grand_plan"] = firm_memory.read_grand_plan()
            ui.log_event("[cyan]Memory[/cyan] grand_plan.md written")
        else:
            gp = firm_memory.read_grand_plan()
            if gp:
                updates["grand_plan"] = gp

        # Workstream 5B: Git check
        if git_manager is not None:
            gs = git_manager.check_status(state["workspace"])
            updates["git_status"] = gs
            if not gs.get("initialized") or not gs.get("remote"):
                updates["git_remote_pending"] = True
                ui.show_git_alert(
                    "No git remote configured. Connect a GitHub repo to enable automatic commits.",
                    state["workspace"],
                )
                ui.log_event("[yellow]Git[/yellow] no remote — alert shown (non-blocking)")
    else:
        firm_memory.append_key_decision(
            "Manager",
            f"Revision {rev} plan produced to address gate/chamber feedback.",
        )

    if rev == 0:
        phase_count_for_resume = plan.count("### Phase") or plan.count("## Phase") or 1
        resume_state.save_checkpoint(
            {
                **state,
                **updates,
                "constitution": updates.get("constitution", state.get("constitution", "")),
                "resume_summary": f"Locked plan created with {phase_count_for_resume} phase(s).",
            },
            "recruiter_spawn",
            node_name="manager_plan",
            checkpoint_reason="initial plan created",
        )

    return updates


async def explore_and_research_node(state: FirmState) -> dict:
    """
    Scenario Explorer and Product Champion Research run in parallel before the chamber.
    Exploration seeds 3 design alternatives; Research gathers competitor insights.
    Both write to independent state fields so there is no write conflict.
    """
    ui.log_event("[bold blue]Chamber[/bold blue] — Scenario Explorer + Research running in parallel...")

    async def _explore() -> str:
        report = await scenario_explorer_agent.explore(state["task"], state["plan"])
        lines = [l for l in report.strip().splitlines() if l.strip()]
        approach_lines = [l for l in lines if l.startswith("## Approach") or l.startswith("# Approach")]
        summary = ", ".join(l.replace("## ", "").replace("# ", "") for l in approach_lines[:3]) or "complete"
        ui.log_event(f"[blue]Explorer[/blue] {summary}")
        return report

    async def _research() -> str:
        if not web_fetch_enabled():
            ui.log_event("[yellow]Research[/yellow] skipped — web fetch disabled")
            return (
                "## Research Unavailable\n\n"
                "Online URL fetch is disabled by configuration, so the researcher did not browse the web."
            )
        # scenarios="" because exploration hasn't completed yet; runs concurrently
        report = await researcher_agent.research(state["task"], state["plan"], scenarios="")
        lines = [l for l in report.strip().splitlines() if l.strip()]
        non_json = [l for l in lines if not l.startswith("{") and not l.startswith("[")]
        summary = non_json[0][:100] if non_json else "complete"
        ui.log_event(f"[blue]Research[/blue] {summary}")
        return report

    exp_report, res_report = await asyncio.gather(_explore(), _research())
    return {
        "exploration_report": exp_report,
        "research_report": res_report,
        "events": ["Scenario Explorer seeded 3 alternative designs", "Product Champion completed competitor research"],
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
        # Count sentences/paragraphs as a proxy for substance
        lines = [l for l in text.strip().splitlines() if l.strip()]
        headings = [l for l in lines if l.startswith("#")]
        summary = headings[0].lstrip("# ") if headings else f"{len(lines)} lines"
        ui.log_event(f"[blue]Chamber r{round_num}[/blue] [{speaker[:12]}] {summary}")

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

    # Strong model produces the Briefing Package — rationale, tripwires, summon budget
    ui.log_event("[cyan]Manager[/cyan] producing Briefing Package...")
    briefing = await manager.produce_briefing_package(state["task"], refined)
    budget = int(briefing.get("summon_budget", 2))
    tripwires = briefing.get("tripwires", [])
    ui.log_event(
        f"[cyan]Briefing[/cyan] summon_budget={budget}, "
        f"tripwires={len(tripwires)}, "
        f"open_questions={len(briefing.get('open_questions', []))}"
    )
    firm_memory.append_key_decision(
        "Chamber",
        "Plan refined after assistant-manager consensus; "
        f"briefing package created with {len(tripwires)} tripwire(s) and "
        f"{len(briefing.get('open_questions', []))} open question(s).",
    )

    return {
        "plan": refined,
        "deliberation": transcript,
        "briefing_package": briefing,
        "summon_budget": budget,
        "summons_used": 0,
        "events": ["Chamber deliberation complete", "Manager refined plan", "Briefing Package produced"],
    }


PLAN_CONDENSE_THRESHOLD = 15  # lines above which the plan gets condensed

# Qt frameworks support offscreen rendering; other GUI frameworks need import-only check
_QT_FRAMEWORKS  = {"PySide6", "PyQt5", "PyQt6"}
_GUI_FRAMEWORKS = {"tkinter", "wx", "kivy", "pygame", "pyglet"} | _QT_FRAMEWORKS

def _is_gui_app(content: str) -> bool:
    return any(
        f"import {lib}" in content or f"from {lib}" in content
        for lib in _GUI_FRAMEWORKS
    )

def _is_qt_app(content: str) -> bool:
    return any(
        f"import {lib}" in content or f"from {lib}" in content
        for lib in _QT_FRAMEWORKS
    )


async def recruiter_spawn_node(state: FirmState) -> dict:
    phase = state.get("current_phase", 1)
    resume_brief = state.get("resume_summary", "") if state.get("is_resume") else ""

    # Log dismissal of the previous attempt's team (workers already closed themselves on finish)
    prev = state.get("phase_worker_results", [])
    if prev:
        fired = [r["role_id"] for r in prev]
        ui.log_event(f"[yellow]Recruiter[/yellow] dismissing prior Phase {phase} team: {', '.join(fired)}")

    ui.log_event(f"[bold yellow]Recruiter[/bold yellow] assembling team for Phase {phase}...")
    roles = await recruiter.spawn(
        state["plan"],
        phase=phase,
        allowed_models=state.get("allowed_models"),
        resume_brief=resume_brief,
    )

    # Guard: model must support tool calling (blocks vision-only models and hallucinated names).
    # All installed models are now eligible — no pre-selected pool restriction.
    installed_names = {m["name"] for m in state.get("allowed_models", [])}
    tool_capable = get_tool_capable()
    _FALLBACK = get_model("detail_technician")
    for r in roles:
        model = r.get("model", "")
        if model not in tool_capable or model not in installed_names:
            original = model
            r["model"] = _FALLBACK
            ui.log_event(f"[yellow]Recruiter[/yellow] model override: {original} → {_FALLBACK} for {r['role_id']}")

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
    """Secretary sharpens role spec wording before workers receive their briefs.
    On revision cycles, maps Gate issues directly into the relevant role tasks."""
    roles = state.get("roles", [])
    if not roles:
        return {}
    gate_feedback = state.get("gate_feedback", "")
    revision_count = state.get("revision_count", 0)
    # Only inject gate feedback on revision cycles (not on the initial plan)
    feedback_to_inject = gate_feedback if revision_count > 0 else ""
    if feedback_to_inject:
        ui.log_event(f"[bold yellow]Secretary[/bold yellow] clarifying {len(roles)} role spec(s) + mapping Gate issues...")
    else:
        ui.log_event(f"[bold yellow]Secretary[/bold yellow] clarifying {len(roles)} role spec(s)...")
    clarified = await secretary_agent.clarify(
        roles,
        gate_feedback=feedback_to_inject,
        resume_brief=state.get("resume_summary", "") if state.get("is_resume") else "",
    )
    if state.get("is_resume") and state.get("resume_summary"):
        for role in clarified:
            role["task"] = (
                f"## Resume Context\n{state.get('resume_summary', '')}\n\n"
                "Continue from the saved state. Do not redo already completed work.\n\n"
                f"{role['task']}"
            )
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


async def _run_role_safe(role: dict, completed_results: dict[str, dict], workspace: str, extra_prior: dict | None = None) -> dict:
    """
    Wrapper around _run_role that catches all exceptions and returns an error
    result dict instead of propagating. Keeps a single worker failure from
    killing the whole workers_node.
    """
    try:
        return await _run_role(role, completed_results, workspace, extra_prior=extra_prior)
    except Exception as exc:
        error = str(exc)
        ui.log_event(f"[red]Worker error[/red] {role['role_id']}: {error[:100]}")
        return {
            "role_id":    role["role_id"],
            "title":      role.get("title", role["role_id"]),
            "model":      role.get("model", ""),
            "output":     f"[WORKER_ERROR] {error}",
            "sandbox":    {"ran": False, "exit_code": 1, "stdout": "", "stderr": error, "files_created": []},
            "_error":     error,
            "_failed_role": role,
        }


async def _run_role(role: dict, completed_results: dict[str, dict], workspace: str, extra_prior: dict | None = None) -> dict:
    """Run one role via the tool-calling agent loop.

    extra_prior: optional result dict injected as an additional prior_output,
    used by the feedback loop to pass checker errors back to the coder.
    """
    deps = role.get("receives_from") or []
    if isinstance(deps, str):
        deps = [deps]

    prior = [completed_results[d] for d in deps if d in completed_results]
    if extra_prior:
        prior.append(extra_prior)

    if prior:
        dep_names = ", ".join(p["role_id"] for p in prior)
        ui.append_agent(role["role_id"], f"← receiving output from: {dep_names}\n")

    role["_current_phase"] = role.get("_current_phase", 1)
    tool_experience = firm_memory.read_relevant_tool_experiences(
        role.get("task", ""),
        tools=_infer_relevant_tools(role.get("task", "")),
        role_hint=role.get("title", ""),
        limit=3,
    )
    if tool_experience:
        role["_tool_experience"] = tool_experience

    if _mnemo_bridge is not None and mnemonic_os_enabled():
        try:
            if _mnemo_bridge.is_mnemonic_os_available():
                role_query = f"{role.get('task', '')} {role.get('title', '')}".strip()
                hits = _mnemo_bridge.query_mnemonic_os(role_query, top_k=3)
                if hits:
                    lines = ["## MnemonicOS Context"]
                    for hit in hits:
                        t = hit.get("type", "note")
                        title = hit.get("title", "")
                        excerpt = hit.get("excerpt", hit.get("summary", ""))
                        lines.append(f"- [{t}] {title}: {str(excerpt)[:150]}")
                    role["_mnemonic_context"] = "\n".join(lines)
        except Exception:
            pass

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

    # Worker fires itself — panel closes immediately when the task is done
    ui.close_agent(role["role_id"], role, result.get("output", ""), sb, status="DONE")

    return result


MAX_WORKER_RETRIES = 3   # per-worker verify-revise cycles before escalating to Manager


async def _worker_verify_files(files: list[str], workspace: Path) -> tuple[bool, str]:
    """
    Lightweight per-worker verification: syntax check + subprocess import check.
    Returns (passed, error_message). Only checks .py files; non-py files always pass.
    GUI apps skip the import check (they timeout by design) and pass on syntax-OK.
    """
    _env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(workspace)}

    for rel in files:
        if not rel.endswith(".py"):
            continue

        full = workspace / rel
        if not full.exists():
            return False, f"File not found on disk: {rel}"

        content = full.read_text(errors="replace")

        # 1. Syntax check — zero cost
        try:
            ast.parse(content)
        except SyntaxError as e:
            return False, f"SyntaxError in {rel}: {e}"

        # 2. Import check — subprocess, 10s timeout.
        #    GUI apps block on display; skip import check for them (syntax-OK is enough).
        if _is_gui_app(content):
            continue

        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-c",
                (
                    f"import importlib.util; "
                    f"spec = importlib.util.spec_from_file_location('_m', '{full}'); "
                    f"m = importlib.util.module_from_spec(spec); "
                    f"spec.loader.exec_module(m)"
                ),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(workspace),
                env=_env,
            )
            try:
                _, err_b = await asyncio.wait_for(proc.communicate(), timeout=10)
                if proc.returncode != 0:
                    err_txt = err_b.decode(errors="replace").strip()
                    return False, f"Import error in {rel}: {err_txt[:500]}"
            except asyncio.TimeoutError:
                proc.kill()
                await proc.communicate()
                # Timeout on a non-GUI module = blocking module-level code.
                # Return as failure so the worker can fix it.
                return False, f"Import timeout in {rel}: module-level code is blocking (10s limit)"
        except Exception as exc:
            return False, f"Import check exception for {rel}: {exc}"

    return True, ""


COMPRESS_THRESHOLD = 20  # events since last compression before Summarizer fires
MAX_FEEDBACK_ITERATIONS = 4  # max coder→checker cycles before giving up

_CHECKER_LOOP_INSTRUCTIONS = (
    "\n\n## Loop Signalling — REQUIRED\n"
    "After running your checks, you MUST end your response with exactly one of:\n"
    "- `[LOOP_DONE]` — all checks passed, no further revision needed\n"
    "- `[LOOP_CONTINUE]` — bugs found; the coder will revise based on your report\n\n"
    "If you output `[LOOP_CONTINUE]`, include the exact error messages, file names, "
    "and line numbers so the coder knows precisely what to fix."
)


def _inject_checker_instructions(role: dict) -> dict:
    """Return a copy of the checker role with loop signalling instructions appended."""
    return {**role, "task": role["task"] + _CHECKER_LOOP_INSTRUCTIONS}


async def _run_feedback_loop(
    coder: dict,
    coder_initial_result: dict,
    checker: dict,
    completed_results: dict[str, dict],
    workspace: str,
) -> tuple[dict, dict]:
    """
    Run a coder→checker feedback loop until the checker signals [LOOP_DONE]
    or MAX_FEEDBACK_ITERATIONS is reached.

    coder_initial_result: the coder's already-completed first-pass result (so we
    don't run it twice). Subsequent iterations re-run the coder with checker feedback.
    """
    checker_with_signal = _inject_checker_instructions(checker)
    coder_result: dict = coder_initial_result
    checker_result: dict = {}

    for iteration in range(MAX_FEEDBACK_ITERATIONS):
        iter_label = f"iteration {iteration + 1}/{MAX_FEEDBACK_ITERATIONS}"

        if iteration > 0:
            # Feed the checker's error report back to the coder for revision
            feedback_summary = {
                "role_id": checker["role_id"],
                "title": f"Checker feedback (iteration {iteration})",
                "output": checker_result.get("output", ""),
            }
            ui.log_event(f"[yellow]FeedbackLoop[/yellow] {coder['role_id']} revising ({iter_label})")
            coder_result = await _run_role_safe(coder, completed_results, workspace, extra_prior=feedback_summary)
            completed_results[coder["role_id"]] = coder_result

        # ── Run checker ──────────────────────────────────────────────────────
        ui.log_event(f"[yellow]FeedbackLoop[/yellow] {checker['role_id']} checking ({iter_label})")
        checker_result = await _run_role_safe(checker_with_signal, completed_results, workspace)
        completed_results[checker["role_id"]] = checker_result

        checker_output = checker_result.get("output", "")
        if "[LOOP_DONE]" in checker_output:
            ui.log_event(f"[green]FeedbackLoop[/green] {checker['role_id']} passed — loop complete")
            break
        if "[LOOP_CONTINUE]" in checker_output:
            if iteration < MAX_FEEDBACK_ITERATIONS - 1:
                ui.log_event(f"[yellow]FeedbackLoop[/yellow] checker found issues — feeding back to coder")
            else:
                ui.log_event(f"[red]FeedbackLoop[/red] max iterations reached — proceeding with last state")
        else:
            # No explicit signal: treat as done (checker didn't request another pass)
            ui.log_event(f"[green]FeedbackLoop[/green] no loop signal from checker — treating as done")
            break

    return coder_result, checker_result


async def workers_node(state: FirmState) -> dict:
    """
    DAG executor. Roles run level by level (topological order).
    Within each level, roles on different models run in parallel;
    same-model roles serialize naturally through Ollama's queue.
    Summarizer fires only when accumulated events exceed COMPRESS_THRESHOLD.

    Feedback loops: if a checker role has `checker_for` pointing to a coder role,
    those two roles are run as a coder→checker→coder micro-loop instead of the
    normal one-shot execution. The checker is removed from its normal DAG level
    and the loop fires immediately after the coder completes.
    """
    # Workstream 4A: Enable BUILD directive mode in GUI
    ui.set_build_mode(True)

    roles = state["roles"]
    current_phase = state.get("current_phase", 1)
    # Attach gate feedback directly to each role so workers receive it in their
    # system prompt, bypassing any summarization that might strip specifics.
    gate_feedback = state.get("gate_feedback", "")
    revision_count = state.get("revision_count", 0)
    if gate_feedback and revision_count > 0:
        for role in roles:
            role["_gate_feedback"] = gate_feedback
    if state.get("is_resume") and state.get("resume_summary"):
        for role in roles:
            role["_resume_brief"] = state.get("resume_summary", "")
    for role in roles:
        role["_current_phase"] = current_phase

    # ── Identify feedback loop pairs ─────────────────────────────────────────
    # checker_for_map: coder_role_id → checker role dict
    role_map: dict[str, dict] = {r["role_id"]: r for r in roles}
    checker_for_map: dict[str, dict] = {}
    checker_ids: set[str] = set()
    for r in roles:
        target = r.get("checker_for")
        if target and target in role_map:
            checker_for_map[target] = r
            checker_ids.add(r["role_id"])

    if checker_for_map:
        pairs = ", ".join(f"{c}→{ch['role_id']}" for c, ch in checker_for_map.items())
        ui.log_event(f"[yellow]FeedbackLoop[/yellow] detected pair(s): {pairs}")

    # Remove checker roles from the DAG — they run via feedback loop, not normally
    dag_roles = [r for r in roles if r["role_id"] not in checker_ids]
    levels = _build_levels(dag_roles)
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
                result = await _run_role_safe(role, completed_results, state["workspace"])
                results.append(result)
            return results

        group_results = await asyncio.gather(*[run_model_group(g) for g in by_model.values()])
        level_results = [r for group in group_results for r in group]

        for r in level_results:
            completed_results[r["role_id"]] = r

        # ── After each level, trigger feedback loops for completed coders ────
        loop_results: list[dict] = []
        for r in level_results:
            checker = checker_for_map.get(r["role_id"])
            if checker:
                # Replace the one-shot coder result with the loop's final coder result
                coder_final, checker_final = await _run_feedback_loop(
                    r, r, checker, completed_results, state["workspace"]
                )
                # Update completed_results with final states
                completed_results[r["role_id"]] = coder_final
                completed_results[checker["role_id"]] = checker_final
                # Swap coder result in level_results and add checker
                for i, lr in enumerate(level_results):
                    if lr["role_id"] == r["role_id"]:
                        level_results[i] = coder_final
                        break
                loop_results.append(checker_final)

        all_results.extend(level_results)
        all_results.extend(loop_results)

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

    # ── Recovery pass ────────────────────────────────────────────────────────
    # For every worker that raised an exception, ask the Recruiter to produce a
    # corrected role spec and retry once. If the retry also fails, the error
    # result stays in all_results so the gate/Manager can see it and replan.
    failed = [r for r in all_results if r.get("_error")]
    if failed:
        ui.log_event(f"[bold yellow]Recruiter[/bold yellow] recovering {len(failed)} failed worker(s)...")
        allowed_names = {m["name"] for m in state.get("allowed_models", [])}

        for bad in failed:
            error        = bad["_error"]
            original     = bad["_failed_role"]
            role_id      = original["role_id"]

            replacement = await recruiter.respawn_failed(
                original, error, state["plan"], state.get("allowed_models")
            )

            if replacement is None:
                ui.log_event(
                    f"[red]Escalate[/red] {role_id}: Recruiter could not fix — "
                    "Manager will replan after gate review"
                )
                continue

            # Apply model guard to replacement
            if replacement.get("model") not in allowed_names:
                replacement["model"] = "qwen2.5-coder:32b"

            ui.log_event(
                f"[yellow]Recovery[/yellow] retrying {role_id} → "
                f"{replacement['role_id']} ({replacement['model']})"
            )
            ui.add_agent(replacement)

            retry = await _run_role_safe(replacement, completed_results, state["workspace"])

            if retry.get("_error"):
                ui.log_event(
                    f"[red]Escalate[/red] {role_id}: still failing after recovery — "
                    "Manager will replan after gate review"
                )
                # Leave the original bad result in all_results (gate will see it)
            else:
                # Swap bad result for the successful recovery result
                all_results = [retry if r is bad else r for r in all_results]
                completed_results[retry["role_id"]] = retry
                ui.log_event(f"[green]Recovery[/green] {role_id} recovered successfully")

    # Strip internal recovery keys before returning to keep state clean
    for r in all_results:
        r.pop("_error", None)
        r.pop("_failed_role", None)

    events = [f"Worker {r['role_id']} completed" for r in all_results]
    return {
        "worker_results": all_results,
        "phase_worker_results": all_results,   # replace with this phase's results
        "per_worker_verify": {},               # reset for this phase's verify loop
        "worker_revision_counts": {},          # reset per-worker revision counters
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

            # GUI apps: import check + Qt offscreen run (instead of direct execution)
            if _is_gui_app(content):
                # 1. Import check — verifies all deps resolve and module-level code runs cleanly.
                #    Does NOT execute __main__, so no display is required.
                module_stem = Path(rel).stem
                _env_base = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
                try:
                    proc = await asyncio.create_subprocess_exec(
                        sys.executable, "-c",
                        f"import sys; sys.path.insert(0, '.'); import {module_stem}",
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        cwd=str(ws),
                        env=_env_base,
                    )
                    try:
                        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=10)
                        err_txt = err_b.decode(errors="replace").strip()
                        if proc.returncode == 0:
                            entry["checks"].append("import: OK")
                        else:
                            entry["checks"].append(f"import: FAILED (exit {proc.returncode})")
                            if err_txt:
                                entry["checks"].append(f"import stderr: {err_txt[:200]}")
                    except asyncio.TimeoutError:
                        proc.kill()
                        await proc.communicate()
                        entry["checks"].append("import: timeout (module-level code blocking)")
                except Exception as exc:
                    entry["checks"].append(f"import ERROR: {exc}")

                # 2. Qt apps: run with offscreen platform — exercises widget init + layout
                #    without needing a real display. Timeout is expected (blocks on app.exec()).
                if _is_qt_app(content):
                    try:
                        proc = await asyncio.create_subprocess_exec(
                            sys.executable, str(full),
                            stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.PIPE,
                            cwd=str(ws),
                            env={**_env_base, "QT_QPA_PLATFORM": "offscreen"},
                        )
                        try:
                            out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=5)
                            out_txt = out_b.decode(errors="replace").strip()
                            err_txt = err_b.decode(errors="replace").strip()
                            entry["checks"].append(f"run (offscreen): exit {proc.returncode}")
                            if out_txt:
                                entry["checks"].append(f"stdout: {out_txt[:300]}")
                            if err_txt:
                                entry["checks"].append(f"stderr: {err_txt[:300]}")
                        except asyncio.TimeoutError:
                            proc.kill()
                            await proc.communicate()
                            entry["checks"].append(
                                "run (offscreen): timeout after 5s (app running, blocking on event loop — expected)"
                            )
                    except Exception as exc:
                        entry["checks"].append(f"run (offscreen) ERROR: {exc}")

                report.append(entry)
                ui.log_event(f"[magenta]Verify[/magenta] {rel}: {' | '.join(entry['checks'])}")
                continue

            # Quick execution check — 5s timeout, interactive apps will timeout (that's fine)
            try:
                proc = await asyncio.create_subprocess_exec(
                    sys.executable, str(full),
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


# ---------------------------------------------------------------------------
# Per-worker verify-revise loop (runs before the phase-level verify_node)
# ---------------------------------------------------------------------------

async def worker_verify_node(state: FirmState) -> dict:
    """
    Lightweight per-worker verification loop node.
    Runs syntax + import checks on each worker's output files.
    Only re-checks workers whose previous verify result was cleared (i.e. just revised).
    Workers that already passed are skipped.
    """
    ws = Path(state["workspace"])
    per_verify: dict = dict(state.get("per_worker_verify", {}))
    revision_counts: dict = dict(state.get("worker_revision_counts", {}))

    for result in state.get("phase_worker_results", []):
        role_id = result["role_id"]

        # Already passed — nothing to do
        if per_verify.get(role_id, {}).get("passed"):
            continue

        # Exhausted retries — let manager_targeted_assist handle it, don't re-check here
        if revision_counts.get(role_id, 0) >= MAX_WORKER_RETRIES:
            continue

        files = result.get("sandbox", {}).get("files_created", [])
        py_files = [f for f in files if f.endswith(".py")]
        if not py_files:
            # No Python files to verify — treat as pass
            per_verify[role_id] = {"passed": True, "error": ""}
            continue

        ui.log_event(f"[bold yellow]WorkerVerify[/bold yellow] {role_id} — checking {len(py_files)} file(s)...")
        passed, error = await _worker_verify_files(files, ws)
        per_verify[role_id] = {"passed": passed, "error": error}

        if passed:
            ui.log_event(f"[green]WorkerVerify[/green] {role_id}: PASS")
        else:
            attempt = revision_counts.get(role_id, 0)
            ui.log_event(
                f"[yellow]WorkerVerify[/yellow] {role_id}: FAIL "
                f"(attempt {attempt}/{MAX_WORKER_RETRIES}) — {error[:100]}"
            )

    n_pass = sum(1 for v in per_verify.values() if v.get("passed"))
    n_total = len(per_verify)
    return {
        "per_worker_verify": per_verify,
        "events": [f"WorkerVerify: {n_pass}/{n_total} passed"],
    }


def route_worker_verify(state: FirmState) -> str:
    """
    After worker_verify_node:
    - All pass → "verify" (phase-level final check)
    - Some fail, retries remain → "worker_revise"
    - All failed and all exhausted → "worker_targeted_assist"
    """
    per_verify = state.get("per_worker_verify", {})
    revision_counts = state.get("worker_revision_counts", {})

    failed = [rid for rid, v in per_verify.items() if not v.get("passed")]
    if not failed:
        return "verify"

    any_retries_left = any(revision_counts.get(rid, 0) < MAX_WORKER_RETRIES for rid in failed)
    if any_retries_left:
        return "worker_revise"

    return "worker_targeted_assist"


async def worker_revise_node(state: FirmState) -> dict:
    """
    Re-runs workers that failed verification, injecting the exact error trace.
    Only processes workers that still have retries remaining.
    Clears their per_worker_verify entry so worker_verify_node re-checks them.
    """
    per_verify: dict = dict(state.get("per_worker_verify", {}))
    revision_counts: dict = dict(state.get("worker_revision_counts", {}))
    phase_results: list[dict] = list(state.get("phase_worker_results", []))
    completed_results = {r["role_id"]: r for r in phase_results}

    to_revise = [
        rid for rid, v in per_verify.items()
        if not v.get("passed") and revision_counts.get(rid, 0) < MAX_WORKER_RETRIES
    ]

    for role_id in to_revise:
        error = per_verify[role_id]["error"]
        orig = next((r for r in phase_results if r["role_id"] == role_id), None)
        if orig is None:
            continue

        attempt = revision_counts.get(role_id, 0) + 1
        ui.log_event(
            f"[bold yellow]WorkerRevise[/bold yellow] {role_id} "
            f"— attempt {attempt}/{MAX_WORKER_RETRIES}"
        )
        ui.add_agent(orig)

        # Inject exact error trace; worker.execute reads _verify_error and adds it to system prompt
        revised_role = {**orig, "_verify_error": error}
        revised = await _run_role_safe(revised_role, completed_results, state["workspace"])

        if not revised.get("_error"):
            phase_results = [revised if r["role_id"] == role_id else r for r in phase_results]
            completed_results[role_id] = revised
            ui.log_event(f"[green]WorkerRevise[/green] {role_id} revised successfully")
        else:
            ui.log_event(f"[red]WorkerRevise[/red] {role_id} still failing after revision")

        revision_counts[role_id] = attempt
        per_verify.pop(role_id, None)  # clear so worker_verify_node re-checks

    # Strip internal keys before storing
    for r in phase_results:
        r.pop("_error", None)
        r.pop("_failed_role", None)

    return {
        "phase_worker_results": phase_results,
        "per_worker_verify": per_verify,
        "worker_revision_counts": revision_counts,
        "events": [f"WorkerRevise: revised {len(to_revise)} worker(s)"],
    }


async def worker_targeted_assist_node(state: FirmState) -> dict:
    """
    Escalation node: called when a worker exhausts MAX_WORKER_RETRIES.
    Asks Manager for a single concrete implementation hint, then retries once more.
    After this node, routing always proceeds to verify (the phase-level check).
    """
    per_verify: dict = dict(state.get("per_worker_verify", {}))
    revision_counts: dict = dict(state.get("worker_revision_counts", {}))
    phase_results: list[dict] = list(state.get("phase_worker_results", []))
    completed_results = {r["role_id"]: r for r in phase_results}

    exhausted = [
        rid for rid, v in per_verify.items()
        if not v.get("passed") and revision_counts.get(rid, 0) >= MAX_WORKER_RETRIES
    ]

    for role_id in exhausted:
        error = per_verify[role_id]["error"]
        orig = next((r for r in phase_results if r["role_id"] == role_id), None)
        if orig is None:
            continue

        ui.log_event(
            f"[bold red]WorkerEscalate[/bold red] {role_id} — "
            f"exhausted {MAX_WORKER_RETRIES} retries, requesting Manager hint..."
        )

        hint = await manager.targeted_assist(
            role_title=orig.get("title", role_id),
            error=error,
            code_summary=orig.get("output", "")[:500],
        )
        ui.log_event(f"[cyan]ManagerAssist[/cyan] {role_id}: hint received")

        # One final attempt with the Manager's hint appended to the error context
        combined_error = f"{error}\n\n## Manager Implementation Hint\n{hint}"
        ui.add_agent(orig)
        revised_role = {**orig, "_verify_error": combined_error}
        revised = await _run_role_safe(revised_role, completed_results, state["workspace"])

        if not revised.get("_error"):
            phase_results = [revised if r["role_id"] == role_id else r for r in phase_results]
            completed_results[role_id] = revised
            ui.log_event(f"[green]WorkerEscalate[/green] {role_id} recovered with Manager hint")
        else:
            ui.log_event(
                f"[red]WorkerEscalate[/red] {role_id} still failing — "
                "passing to Gate for phase-level review"
            )

    # Strip internal keys
    for r in phase_results:
        r.pop("_error", None)
        r.pop("_failed_role", None)

    return {
        "phase_worker_results": phase_results,
        "per_worker_verify": {},  # clear so verify_node does a fresh full scan
        "events": [f"WorkerEscalate: handled {len(exhausted)} exhausted worker(s)"],
    }


_ENV_ERROR_SIGNALS = (
    "importerror", "modulenotfounderror", "no module named", "cannot import",
    "import error", "missing module", "pip install", "not installed",
    "command not found", "no such file or directory",
)

_SCOPE_SIGNALS = (
    "wrong output", "wrong type", "wrong format", "unexpected output",
    "shape mismatch", "different structure", "not what was requested",
)


def _classify_failure(feedback: str) -> str:
    """Classify a gate failure into ENVIRONMENT, SCOPE, or LOGIC."""
    lower = feedback.lower()
    if any(sig in lower for sig in _ENV_ERROR_SIGNALS):
        return "ENVIRONMENT"
    if any(sig in lower for sig in _SCOPE_SIGNALS):
        return "SCOPE"
    return "LOGIC"


async def gate_node(state: FirmState) -> dict:
    import json as _json
    phase = state.get("current_phase", 1)
    ui.log_event(f"[bold magenta]Gate[/bold magenta] — reviewing Phase {phase} milestone...")
    raw = await manager.review(
        state["plan"],
        state.get("phase_worker_results", []),
        state.get("verification_report", []),
        current_phase=phase,
        revision_count=state.get("revision_count", 0),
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

    updates: dict = {
        "gate_raw": raw,
        "gate_decision": decision,
        "gate_feedback": raw,
        "events": [f"Gate phase {phase}: {decision}"],
    }

    gate_fb_path = Path(state["workspace"]) / ".aifirm" / "gate_feedback.json"

    # Track obstacle on failure
    if decision in ("NEEDS_REVISION", "FAILED"):
        obstacle_type = _classify_failure(raw)
        retry_count = state.get("obstacle_retry_count", 0) + 1
        ui.log_event(f"[magenta]Gate[/magenta] obstacle #{retry_count}: {obstacle_type}")
        updates["obstacle_retry_count"] = retry_count
        updates["last_obstacle_type"] = obstacle_type
        if decision == "FAILED":
            updates["phase_failure_cause"] = clean[:400]
        firm_memory.append_key_decision(
            "Gate",
            f"Phase {phase} returned {decision} ({obstacle_type}): {clean[:240]}",
        )
        try:
            firm_memory.append_history_trend(
                task=state["task"],
                phase=str(phase),
                event_type="GATE_LOOP",
                description=clean[:80],
                resolution=obstacle_type,
            )
        except Exception:
            pass

        # Write structured gate_feedback.json — workers receive this as a first-class artifact,
        # bypassing any summarization that might strip the specific complaints.
        try:
            gate_fb_path.parent.mkdir(parents=True, exist_ok=True)
            prior_obstacles = []
            if gate_fb_path.exists():
                try:
                    existing = _json.loads(gate_fb_path.read_text())
                    prior_obstacles = existing.get("prior_obstacles", [])
                    # Track whether prior issues were resolved
                    last_category = existing.get("category", "")
                    if last_category:
                        prior_obstacles.append({
                            "obstacle_number": existing.get("obstacle_number", retry_count - 1),
                            "category": last_category,
                            "still_present": True,  # Gate re-raised an issue → likely unresolved
                        })
                except Exception:
                    pass
            gate_fb_path.write_text(_json.dumps({
                "phase": phase,
                "obstacle_number": retry_count,
                "category": obstacle_type,
                "raw_feedback": clean,
                "must_fix_before_proceeding": True,
                "prior_obstacles": prior_obstacles,
            }, indent=2))
        except Exception as exc:
            ui.log_event(f"[dim]Gate[/dim] could not write gate_feedback.json: {exc}")

        # For escalations (retry_count >= 3), inject a drift correction into feedback
        if retry_count >= 3:
            constitution = state.get("constitution", firm_memory.get_constitution())
            if constitution:
                obj_line = ""
                for line in constitution.splitlines():
                    if line.startswith("## Primary Objective"):
                        continue
                    if obj_line == "" and line.strip() and not line.startswith("#"):
                        obj_line = line.strip()
                        break
                if obj_line:
                    correction = (
                        f"\n\n[DRIFT CORRECTION] Primary objective is still: \"{obj_line}\". "
                        f"The current obstacle ({obstacle_type}) is an implementation problem. "
                        "Resolve it within the current phase. Do not create a new phase."
                    )
                    updates["gate_feedback"] = raw + correction

    else:
        # Phase complete or approved — clear the gate_feedback artifact so next
        # phase workers don't inherit stale revision requirements.
        firm_memory.append_key_decision(
            "Gate",
            f"Phase {phase} accepted with decision {decision}.",
        )
        try:
            if gate_fb_path.exists():
                gate_fb_path.unlink()
        except Exception:
            pass

    return updates


async def phase_review_node(state: FirmState) -> dict:
    """
    Chamber quality gate: both agents review actual artifacts before phase advance
    or final approval. If either flags issues, rework is triggered.

    Gate 2 veto budget:
      - veto_count < 2 → rework (recruiter_spawn)
      - veto_count >= 2, unanimous → force_escalation (GATE2_DEADLOOP) + rework
      - veto_count >= 2, split → auto-approve with warning
    """
    phase = state.get("current_phase", 1)
    gate = state.get("gate_decision", "")
    label = "final" if gate == "APPROVED" else f"Phase {phase}"
    veto_count = state.get("phase_review_veto_count", 0)
    # 2A — carry forward prior veto feedback before overwriting
    prior_veto_feedback = state.get("chamber_veto_feedback", "")

    ui.log_event(
        f"[bold blue]Chamber review[/bold blue] — checking {label} artifacts"
        + (f" (veto #{veto_count})" if veto_count > 0 else "") + "..."
    )

    async def on_review(speaker: str, text: str) -> None:
        lines = [l for l in text.strip().splitlines() if l.strip()]
        headings = [l for l in lines if l.startswith("#")]
        summary = headings[0].lstrip("# ") if headings else f"{len(lines)} lines"
        ui.log_event(f"[blue]Review[/blue] [{speaker[:12]}] {summary}")

    product_v, tech_v = await assistant_managers.review_phase(
        state["task"],
        state["plan"],
        phase,
        state.get("phase_worker_results", []),
        state.get("verification_report", []),
        on_review=on_review,
        veto_count=veto_count,
        prior_veto_feedback=prior_veto_feedback,
    )

    product_ok = "[PHASE_OK]" in product_v
    tech_ok    = "[PHASE_OK]" in tech_v

    if product_ok and tech_ok:
        ui.log_event("[blue]Chamber review[/blue] → both agents satisfied — proceeding")
        firm_memory.append_key_decision(
            "Chamber Review",
            f"{label} artifacts accepted by both review agents.",
        )
        resume_state.save_checkpoint(
            {
                **state,
                "resume_summary": f"{label} accepted by chamber review.",
            },
            "cleanup",
            node_name="phase_review",
            checkpoint_reason="phase review accepted",
        )
        return {
            "chamber_prior_veto_feedback": prior_veto_feedback,
            "events": [f"Chamber review: PHASE_OK ({label})"],
        }

    # ── Veto path ────────────────────────────────────────────────────────────
    product_veto = not product_ok
    tech_veto    = not tech_ok
    unanimous    = product_veto and tech_veto

    # 2B — build structured veto feedback
    veto_parts = []
    if product_veto:
        veto_parts.append(f"[Product Champion veto — blocking]\n{product_v[:400]}")
    if tech_veto:
        veto_parts.append(f"[Tech Specialist veto — blocking]\n{tech_v[:400]}")
    new_veto_feedback = "\n\n".join(veto_parts)

    # 2C — increment veto count
    new_veto_count = veto_count + 1

    ui.log_event(
        f"[blue]Chamber review[/blue] → {'unanimous' if unanimous else 'split'} veto "
        f"(#{new_veto_count}) — rework needed"
    )
    firm_memory.append_key_decision(
        "Chamber Review",
        f"{label} received a {'unanimous' if unanimous else 'split'} veto "
        f"(#{new_veto_count}).",
    )

    updates: dict = {
        "chamber_prior_veto_feedback": prior_veto_feedback,  # 2A
        "chamber_veto_feedback":       new_veto_feedback,    # 2B
        "phase_review_veto_count":     new_veto_count,       # 2C
        "gate_feedback":               new_veto_feedback,
    }

    # 2D — transparency: mark Gate 1 PHASE_COMPLETE as overridden
    if gate == "PHASE_COMPLETE":
        updates["gate_decision"] = "PHASE_COMPLETE_VETOED"
        updates["events"] = [
            f"Gate 2 override: chamber vetoed after Gate 1 PHASE_COMPLETE (veto #{new_veto_count})"
        ]
    else:
        updates["events"] = [
            f"Chamber review: {'unanimous' if unanimous else 'split'} veto #{new_veto_count} ({label})"
        ]

    # ── Veto budget enforcement (Change 4) ───────────────────────────────────
    if new_veto_count >= 2:
        if unanimous:
            # Escalate to super-manager on next manager revision
            updates["force_escalation"] = True
            updates["events"] = (updates.get("events", []) +
                                 [f"GATE2_DEADLOOP: unanimous veto #{new_veto_count} — escalation flagged"])
            ui.log_event("[bold red]Gate 2[/bold red] DEADLOOP — force escalation set")
        else:
            # Split veto after budget exhausted → auto-approve
            ui.log_event(
                f"[blue]Chamber review[/blue] → split veto #{new_veto_count} after budget — auto-approving"
            )
            # Write warning to task_memory.md Phase History
            try:
                tm_path = Path(state["workspace"]) / ".aifirm" / "task_memory.md"
                if tm_path.exists():
                    warning = (
                        f"\n> **[WARNING]** Gate 2 split-veto auto-approved at Phase {phase}, "
                        f"veto #{new_veto_count}. "
                        f"Product Champion: {'veto' if product_veto else 'OK'}, "
                        f"Tech Specialist: {'veto' if tech_veto else 'OK'}. "
                        f"One dissenter after veto budget exhausted — treated as noise.\n"
                    )
                    content = tm_path.read_text()
                    header = "## Phase History"
                    if header in content:
                        idx = content.index(header) + len(header)
                        nl = content.index("\n", idx)
                        content = content[:nl + 1] + warning + content[nl + 1:]
                    else:
                        content += f"\n{header}\n{warning}"
                    tm_path.write_text(content)
            except Exception as exc:
                ui.log_event(f"[dim]Gate 2[/dim] could not write split-veto warning: {exc}")

            updates["gate_decision"] = "CHAMBER_SPLIT_AUTOAPPROVED"
            updates["events"] = (updates.get("events", []) + [
                f"Chamber review: split veto #{new_veto_count} auto-approved ({label})"
            ])

    return updates


def route_phase_review(state: FirmState) -> str:
    gate = state.get("gate_decision", "")
    last = (state.get("events") or [""])[-1]

    # Both agents approved, or split-veto auto-approved after budget exhausted
    if "PHASE_OK" in last or gate == "CHAMBER_SPLIT_AUTOAPPROVED":
        return "cleanup"

    # Vetoes route through manager revision so revision_count pressure applies
    return "manager_plan_revision"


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
    # Workers close themselves on finish; nothing to close here
    ui.log_event(f"[bold blue]Summarizer[/bold blue] archiving — run complete")
    ui.set_summarizer("")

    # ── Harvest to firm memory ────────────────────────────────────────────────
    try:
        gate = state.get("gate_decision", "")
        if gate == "APPROVED":
            outcome = "SUCCESS"
        elif gate == "PHASE_COMPLETE":
            outcome = "PARTIAL"
        else:
            outcome = "FAILURE"

        phase_count = state.get("current_phase", 1)
        rejector_loops = state.get("rejector_plan_count", 0)
        task = state.get("task", "unknown")
        tags = firm_memory._extract_tags(task)

        # Extract learnings from task_memory key decisions section
        task_mem = firm_memory.read_task_memory()
        learnings: list[str] = []
        in_decisions = False
        for line in task_mem.splitlines():
            if "## Key Decisions Made" in line:
                in_decisions = True
                continue
            if in_decisions:
                if line.startswith("##"):
                    break
                if line.strip() and not line.strip().startswith("("):
                    learnings.append(line.strip().lstrip("- "))

        # Include gate feedback as a learning if non-trivial
        feedback = state.get("gate_feedback", "")
        if feedback and len(feedback) > 20 and outcome != "SUCCESS":
            learnings.append(f"Gate feedback: {feedback[:120]}")

        firm_memory.append_firm_memory(
            task_title=task[:60],
            outcome=outcome,
            phase_count=phase_count,
            rejector_loop_count=rejector_loops,
            learnings=learnings,
            tags=tags,
        )

        # Write to pattern library only if a rejection or gate failure occurred
        if rejector_loops > 0 or outcome == "FAILURE":
            if rejector_loops > 0:
                firm_memory.append_pattern(
                    "Planning",
                    f"Rejector challenged plan {rejector_loops} time(s) on task: {task[:60]}",
                )
            if outcome == "FAILURE":
                obstacle = state.get("last_obstacle_type", "LOGIC")
                firm_memory.append_pattern(
                    "Code Safety",
                    f"Task failed ({obstacle} obstacle): {task[:60]}",
                )

        # Append to outcome board
        phase_str = str(phase_count)
        what = learnings[0] if learnings else outcome
        if outcome == "SUCCESS":
            firm_memory.append_board_row(
                "success", task, phase_str, what, "", " ".join(f"#{t}" for t in tags)
            )
        else:
            recovery = state.get("gate_feedback", "")[:40]
            firm_memory.append_board_row(
                "failure", task, phase_str, what, recovery, " ".join(f"#{t}" for t in tags)
            )

        # Write failure report on FAILURE outcome
        if outcome == "FAILURE":
            try:
                _write_failure_report(state)
                ui.log_event("[blue]Memory[/blue] failure report written to meta/reports/")
            except Exception as exc:
                ui.log_event(f"[dim]Failure report error (non-fatal):[/dim] {exc}")

        # Knowledge base harvest — parse phase history and add patterns
        if knowledge_mod is not None:
            try:
                phase_history_text = firm_memory.read_task_memory()
                import re as _re
                for pm in _re.finditer(
                    r"### Phase \d+: ([^\n]+) — (SUCCESS|FAILURE)[^\n]*\n(.*?)(?=\n### Phase|\Z)",
                    phase_history_text, _re.DOTALL
                ):
                    p_name, p_outcome, p_body = pm.group(1), pm.group(2), pm.group(3)
                    cause_m = _re.search(r"\*\*Root cause:\*\* (.+)", p_body)
                    res_m = _re.search(r"\*\*Resolution:\*\* (.+)", p_body)
                    gp_m = _re.search(r"\*\*Good practice:\*\* (.+)", p_body)
                    if p_outcome == "FAILURE" and cause_m and res_m:
                        knowledge_mod.kb().add_pattern(
                            content=f"Root cause: {cause_m.group(1)}. Resolution: {res_m.group(1)}",
                            pattern_type="FAILURE_RECOVERY",
                            tags=firm_memory._extract_tags(task),
                            outcome="FAILURE",
                        )
                    elif p_outcome == "SUCCESS" and gp_m:
                        knowledge_mod.kb().add_pattern(
                            content=f"Phase '{p_name}': {gp_m.group(1)}",
                            pattern_type="CODING",
                            tags=firm_memory._extract_tags(task),
                            outcome="SUCCESS",
                        )
            except Exception as exc:
                ui.log_event(f"[dim]KB harvest error (non-fatal):[/dim] {exc}")

        # Append to global history trend — task complete
        try:
            firm_memory.append_history_trend(
                task=task,
                phase="all",
                event_type="TASK_COMPLETE" if outcome == "SUCCESS" else "TASK_FAILED",
                description=f"{phase_count} phases, {rejector_loops} rejector loops",
                resolution="",
            )
        except Exception as exc:
            pass

        # Archive task_memory
        firm_memory.archive_task_memory(task)
        ui.log_event("[blue]Memory[/blue] firm memory updated and task_memory archived")

    except Exception as exc:
        ui.log_event(f"[dim]Memory harvest error (non-fatal):[/dim] {exc}")

    # Workstream 5E: Final git commit
    if git_manager is not None:
        try:
            success = state.get("gate_decision", "") != "FAILED"
            task_slug = firm_memory._task_slug(state.get("task", "task"))
            git_manager.commit_task_end(state["workspace"], task_slug, success)
        except Exception as exc:
            ui.log_event(f"[dim]Git final commit skipped:[/dim] {exc}")

    try:
        run_id = state.get("run_id", "")
        if run_id:
            if state.get("gate_decision", "") == "FAILED":
                resume_state.mark_failed(state["workspace"], run_id, state)
            else:
                resume_state.mark_complete(state["workspace"], run_id, state)
    except Exception as exc:
        ui.log_event(f"[dim]Resume state finalization skipped:[/dim] {exc}")

    return {"events": ["Run complete"]}


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------

def _extract_phase_name(plan: str, phase_num: int) -> str:
    """Extract phase name from plan string using regex."""
    import re as _re
    match = _re.search(rf"#{1,3} Phase {phase_num}:?\s*([^\n]+)", plan)
    if match:
        return match.group(1).strip()
    return f"Phase {phase_num}"


async def phase_summarize_node(state: FirmState) -> dict:
    """Zero-LLM node — harvests phase data and writes to memory. No model call."""
    phase = state.get("current_phase", 1)
    actual_phase = phase - 1 if state.get("phase_just_completed") and phase > 1 else phase
    outcome = state.get("phase_outcome", "SUCCESS")
    failure_cause = state.get("phase_failure_cause", "")
    failure_resolution = state.get("phase_failure_resolution", "")
    revision_count = state.get("revision_count", 0)
    gate_decision = state.get("gate_decision", "")
    task = state.get("task", "unknown")

    plan = state.get("plan", "")
    phase_name = _extract_phase_name(plan, actual_phase)

    # Derive what_was_done from phase_worker_results titles
    worker_titles = [r.get("title", r.get("role_id", "worker")) for r in state.get("phase_worker_results", [])[:4]]
    what_was_done = "; ".join(worker_titles) if worker_titles else "(no workers)"
    files_produced: list[str] = []
    for result in state.get("phase_worker_results", []):
        files_produced.extend(result.get("sandbox", {}).get("files_created", []))

    # Derive good_practice string
    if outcome == "SUCCESS":
        worker_summary = ", ".join(worker_titles) if worker_titles else "none"
        file_summary = ", ".join(files_produced[:6]) if files_produced else "none"
        if revision_count == 0:
            good_practice = (
                f"Phase passed first attempt. Workers: {worker_summary}. "
                f"Files: {file_summary}."
            )
        else:
            good_practice = (
                f"Recovered after {revision_count} revision(s). "
                f"Workers: {worker_summary}. Files: {file_summary}."
            )
    else:
        good_practice = ""

    # Write to phase history in task_memory
    try:
        firm_memory.append_phase_history(
            phase_num=actual_phase,
            phase_name=phase_name,
            outcome=outcome,
            what_was_done=what_was_done,
            gate_verdict=gate_decision,
            failure_cause=failure_cause,
            resolution=failure_resolution,
            good_practice=good_practice,
        )
    except Exception as exc:
        ui.log_event(f"[dim]phase_summarize: history error (non-fatal):[/dim] {exc}")

    # Write to global history trend
    try:
        event_type = "PHASE_SUCCESS" if outcome == "SUCCESS" else "PHASE_FAILURE"
        firm_memory.append_history_trend(
            task=task,
            phase=str(actual_phase),
            event_type=event_type,
            description=good_practice or failure_cause,
            resolution=failure_resolution,
        )
    except Exception as exc:
        ui.log_event(f"[dim]phase_summarize: trend error (non-fatal):[/dim] {exc}")

    # Check for deadloop on failure
    force_esc = False
    if outcome == "FAILURE":
        try:
            firm_memory.append_failure_log(actual_phase, failure_cause, state.get("gate_feedback", ""))
            if firm_memory.check_deadloop(task, str(actual_phase), "PHASE_FAILURE", threshold=3):
                firm_memory.append_history_trend(
                    task=task, phase=str(actual_phase), event_type="DEADLOOP_DETECTED",
                    description=f"3+ consecutive failures on phase {actual_phase}",
                    resolution="Escalation triggered",
                )
                force_esc = True
                ui.log_event(f"[bold red]Deadloop detected[/bold red] — phase {actual_phase} failed 3+ times")
        except Exception as exc:
            ui.log_event(f"[dim]phase_summarize: deadloop check error (non-fatal):[/dim] {exc}")

    # Light entry in firm memory (with phase tag)
    try:
        learning = failure_cause if outcome == "FAILURE" else good_practice
        firm_memory.append_firm_memory(
            task_title=f"{task[:50]} [Phase {actual_phase}]",
            outcome=outcome,
            phase_count=1,
            rejector_loop_count=0,
            learnings=[learning] if learning else [],
            tags=firm_memory._extract_tags(task),
        )
    except Exception as exc:
        ui.log_event(f"[dim]phase_summarize: firm_memory error (non-fatal):[/dim] {exc}")

    updates: dict = {
        "phase_just_completed": False,
        "events": [f"Phase {actual_phase} summarized ({outcome})"],
    }
    next_entrypoint = "quick_action" if state.get("tier") == "QUICK" else "recruiter_spawn"
    resume_state.save_checkpoint(
        {
            **state,
            "resume_summary": good_practice or failure_cause or f"Phase {actual_phase} summarized.",
        },
        next_entrypoint,
        node_name="phase_summarize",
        phase_checkpoint=True,
        completed_phase=actual_phase,
        checkpoint_reason="phase summarized",
    )
    if force_esc:
        updates["force_escalation"] = True
    return updates


def _write_failure_report(state: FirmState) -> None:
    """Write FAILURE_REPORT_<timestamp>.md to meta/reports/."""
    import re as _re
    from datetime import datetime as _dt
    timestamp = _dt.now().strftime("%Y%m%d_%H%M%S")
    workspace = Path(state.get("workspace", "."))
    report_dir = workspace / "meta" / "reports"
    report_dir.mkdir(parents=True, exist_ok=True)

    phase = state.get("current_phase", 1)
    task = state.get("task", "unknown")
    failure_cause = state.get("phase_failure_cause", state.get("last_obstacle_type", "unknown"))
    revision_count = state.get("revision_count", 0)
    gate_feedback = state.get("gate_feedback", "")[:1200]

    # Extract phase history from task_memory
    task_mem = firm_memory.read_task_memory()
    phase_history = ""
    m = _re.search(r"## Phase History(.*?)(?=\n##|\Z)", task_mem, _re.DOTALL)
    if m:
        phase_history = m.group(1).strip()

    content = (
        f"# FAILURE REPORT\n\n"
        f"**Task:** {task}\n"
        f"**Phase that failed:** {phase}\n"
        f"**Timestamp:** {timestamp}\n\n"
        "## What Was Attempted\n"
        f"{phase_history or '(no phase history recorded)'}\n\n"
        "## Final Failure\n"
        f"- Phase: {phase}\n"
        f"- Root cause: {failure_cause}\n"
        f"- Gate revisions attempted: {revision_count}\n\n"
        "**Last gate feedback:**\n"
        f"```\n{gate_feedback}\n```\n\n"
        "## Suggested Next Steps\n"
        "Restart the task and address the root cause identified above before proceeding.\n"
    )
    report_path = report_dir / f"FAILURE_REPORT_{timestamp}.md"
    report_path.write_text(content)

    try:
        firm_memory.append_failure_log(phase, failure_cause, gate_feedback)
        firm_memory.append_history_trend(
            task=task, phase=str(phase), event_type="TASK_FAILED",
            description=failure_cause, resolution="See FAILURE_REPORT",
        )
    except Exception:
        pass


async def advance_phase_node(state: FirmState) -> dict:
    """Move to the next phase (workers already closed themselves on finish)."""
    import json as _json
    phase = state.get("current_phase", 1)
    next_phase = phase + 1
    ui.log_event(f"[bold magenta]Phase {phase} complete[/bold magenta] → starting Phase {next_phase}")
    # Clear gate_feedback.json — new phase workers must not inherit prior-phase revision requirements.
    try:
        gate_fb_path = Path(state["workspace"]) / ".aifirm" / "gate_feedback.json"
        if gate_fb_path.exists():
            gate_fb_path.unlink()
    except Exception:
        pass
    # Workstream 5D: Git commit for completed phase
    if git_manager is not None:
        try:
            phase_name = _extract_phase_name(state.get("plan", ""), phase)
            task_slug = firm_memory._task_slug(state.get("task", "phase"))
            ok, msg = git_manager.commit_phase(
                workspace=state["workspace"],
                phase_num=phase,
                phase_name=phase_name,
                summary=f"Phase {phase} complete",
                task_slug=task_slug,
            )
            ui.log_event(f"[dim]Git[/dim] {msg}")
        except Exception as exc:
            ui.log_event(f"[dim]Git commit skipped:[/dim] {exc}")

    return {
        "current_phase": next_phase,
        "phase_just_completed": True,
        "phase_outcome": "SUCCESS",
        "roles": [],                   # fire all workers from the completed phase
        "revision_count": 0,          # reset revision budget for new phase
        "obstacle_retry_count": 0,    # reset obstacle budget for new phase
        "last_obstacle_type": "",
        "verification_report": [],
        "phase_review_veto_count": 0,      # reset Gate 2 veto budget for new phase
        "chamber_veto_feedback": "",       # clear veto feedback slate
        "chamber_prior_veto_feedback": "", # clear prior veto feedback
        "events": [f"Phase {phase} complete, advancing to phase {next_phase}"],
    }


_DRIFT_SYSTEM = (
    "You are a goal alignment checker. Your only job is to determine whether a proposed "
    "next step directly advances a task's primary objective. "
    "Respond with exactly one of:\n"
    "  ON_TRACK\n"
    "  DRIFTING: <one sentence describing what the step should be instead>\n"
    "No other output."
)


async def drift_detector_node(state: FirmState) -> dict:
    """
    Checks the proposed next phase/action against the task constitution.
    Inserted between advance_phase and phase_pivot.
    """
    constitution = state.get("constitution", firm_memory.get_constitution())
    if not constitution:
        # No constitution yet — pass through
        return {"events": ["Drift detector: no constitution, passing through"]}

    # Extract primary objective
    obj = ""
    lines = constitution.splitlines()
    in_obj = False
    for line in lines:
        if line.strip() == "## Primary Objective":
            in_obj = True
            continue
        if in_obj:
            if line.startswith("##"):
                break
            if line.strip():
                obj = line.strip()
                break

    if not obj:
        return {"events": ["Drift detector: could not parse objective, passing through"]}

    # Proposed next step: plan excerpt for the current upcoming phase
    phase = state.get("current_phase", 1)
    plan_excerpt = state.get("gate_feedback") or state.get("plan", "")[:300]
    proposed = f"Advance to Phase {phase} of the plan. Current plan context: {plan_excerpt[:250]}"

    ui.log_event(f"[bold blue]Drift detector[/bold blue] checking Phase {phase} alignment...")

    raw = await chat(
        "llama3.1:8b",
        _DRIFT_SYSTEM,
        [
            {
                "role": "user",
                "content": (
                    f"Constitution primary objective: {obj}\n"
                    f"Proposed next step: {proposed}\n\n"
                    "Does the proposed step directly advance the primary objective?\n"
                    "Answer only: ON_TRACK or DRIFTING\n"
                    "If DRIFTING, one sentence: what should the step be instead?"
                ),
            }
        ],
    )

    raw = raw.strip()
    if raw.startswith("ON_TRACK"):
        ui.log_event("[blue]Drift detector[/blue] → ON_TRACK")
        return {"events": ["Drift detector: ON_TRACK"]}

    # DRIFTING
    correction_detail = raw.replace("DRIFTING:", "").strip()
    correction = (
        f"[DRIFT CORRECTION] Primary objective is still: \"{obj}\". "
        f"The current obstacle is an implementation problem. Resolve it within the current phase. "
        f"Do not create a new phase. Suggested correction: {correction_detail}"
    )
    ui.log_event(f"[blue]Drift detector[/blue] → DRIFTING — {correction_detail[:120]}")
    return {
        "gate_feedback": correction,
        "events": [f"Drift detector: DRIFTING — {correction_detail[:60]}"],
    }


def route_drift_detector(state: FirmState) -> str:
    last = (state.get("events") or [""])[-1]
    if "DRIFTING" in last:
        return "manager_refocus"
    return "phase_pivot"


async def manager_refocus_node(state: FirmState) -> dict:
    """
    Single lightweight Manager pass to correct drift before resuming execution.
    Not a full replanning cycle — injects the drift correction and produces
    a targeted patch to the current phase plan.
    """
    ui.log_event("[bold cyan]Manager refocus[/bold cyan] — correcting drift...")
    plan = await manager.replan(state["task"], state.get("gate_feedback", ""))
    ui.set_manager(plan, mode="REFOCUS")
    ui.log_event("[cyan]Manager refocus[/cyan] plan corrected")
    return {
        "plan": plan,
        "events": ["Manager refocus: drift correction applied"],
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


REVISION_CAP = 5

# How many consecutive NEEDS_REVISION cycles before a reactive summon is triggered
_SUMMON_TRIGGER_DEPTH = 4


async def tripwire_check_node(state: FirmState) -> dict:
    """
    After workers complete, check whether any tripwire from the Briefing Package
    has been hit. If so, flag a proactive summon trigger.
    """
    briefing = state.get("briefing_package", {})
    tripwires = briefing.get("tripwires", [])
    if not tripwires:
        return {"events": ["Tripwire check: no tripwires defined"]}

    # Collect evidence from worker outputs + verification
    evidence_parts = []
    for r in state.get("phase_worker_results", []):
        evidence_parts.append(r.get("output", "")[:300])
    for v in state.get("verification_report", []):
        evidence_parts.append(" | ".join(v.get("checks", [])))
    evidence = "\n".join(evidence_parts)[:1000]

    # Ask the execution model to check tripwires — fast classification
    _TRIPWIRE_SYSTEM = (
        "You are checking whether any tripwire condition from a planning document has been triggered. "
        "Output ONLY one of:\n"
        "  CLEAR — no tripwire hit\n"
        "  TRIPWIRE: <exact text of the triggered tripwire>\n"
        "No other output."
    )
    tripwire_list = "\n".join(f"- {t}" for t in tripwires)
    raw = await chat(
        get_model("manager_execution"),
        _TRIPWIRE_SYSTEM,
        [{"role": "user", "content": (
            f"## Tripwires\n{tripwire_list}\n\n"
            f"## Current Evidence\n{evidence}\n\n"
            "Has any tripwire been triggered?"
        )}],
    )

    raw = raw.strip()
    if raw.startswith("TRIPWIRE"):
        triggered = raw.replace("TRIPWIRE:", "").strip()
        ui.log_event(f"[bold red]Tripwire[/bold red] hit: {triggered[:120]}")
        return {
            "gate_feedback": state.get("gate_feedback", "") + f"\n\n[TRIPWIRE HIT] {triggered}",
            "events": [f"Tripwire: {triggered[:80]}"],
        }

    ui.log_event("[green]Tripwire check[/green] — CLEAR")
    return {"events": ["Tripwire check: CLEAR"]}


def route_tripwire(state: FirmState) -> str:
    last = (state.get("events") or [""])[-1]
    if "Tripwire:" in last:
        # Proactive summon if budget allows
        if state.get("summon_budget", 0) > 0:
            return "summon"
    return "verify"


async def summon_node(state: FirmState) -> dict:
    """
    Reactive or proactive summon: invoke the strong model to resolve a deadlock
    or tripwire hit. Budget is decremented on each call.

    Flow:
    1. Execution manager produces an Escalation Packet.
    2. Rejector validates that manager_hypothesis is non-trivial.
    3. If approved, strong model produces a Resolution Artifact.
    4. Resolution artifact is injected into gate_feedback for the next cycle.
    """
    budget = state.get("summon_budget", 0)
    used = state.get("summons_used", 0)

    # Budget guard — should be checked before entering but defensive here too
    if budget <= 0:
        ui.log_event("[red]Summon[/red] budget exhausted — skipping summon")
        return {"events": ["Summon: budget exhausted"]}

    ui.log_event(
        f"[bold cyan]Summon[/bold cyan] invoking strong model "
        f"(budget remaining: {budget}, used: {used})..."
    )

    # Step 1: Execution manager produces Escalation Packet
    packet = await manager.produce_escalation_packet(
        task=state["task"],
        plan=state["plan"],
        gate_feedback=state.get("gate_feedback", ""),
        worker_results=state.get("phase_worker_results", []),
        revision_count=state.get("revision_count", 0),
    )
    ui.log_event(f"[cyan]Summon[/cyan] escalation packet: {packet.get('manager_hypothesis', '')[:100]}")

    # Step 2: Rejector validates the packet
    rj_decision, rj_reason = await rejector.validate_escalation_packet(packet)
    ui.log_rejector("summon", rj_decision, rj_reason)

    if rj_decision != "APPROVED":
        ui.log_event(f"[yellow]Summon[/yellow] Rejector blocked escalation: {rj_reason[:80]}")
        return {
            "gate_feedback": (
                state.get("gate_feedback", "") +
                f"\n\n[SUMMON BLOCKED] Rejector: {rj_reason}. Manager must resolve independently."
            ),
            "events": [f"Summon blocked by Rejector: {rj_reason[:60]}"],
        }

    # Step 3: Strong model resolves the escalation
    ui.log_event("[cyan]Summon[/cyan] Rejector approved — invoking strong model...")
    resolution = await manager.resolve_escalation(
        task=state["task"],
        plan=state["plan"],
        briefing_package=state.get("briefing_package", {}),
        escalation_packet=packet,
    )
    handback = resolution.get("handback", "")
    decision_text = resolution.get("decision", "")
    updated_tripwires = resolution.get("updated_tripwires", [])

    ui.log_event(f"[cyan]Summon[/cyan] resolution: {decision_text[:120]}")
    firm_memory.append_key_decision(
        "Summon",
        f"Strong-model escalation resolved: {decision_text[:240]}",
    )
    try:
        firm_memory.append_grand_plan_escalation(
            reason=packet.get("manager_hypothesis", "")[:160],
            decision=decision_text[:160],
            model_name=get_model("manager"),
        )
    except Exception:
        pass

    # Update briefing package with any new tripwires
    updated_briefing = dict(state.get("briefing_package", {}))
    if updated_tripwires:
        existing = updated_briefing.get("tripwires", [])
        updated_briefing["tripwires"] = existing + updated_tripwires

    new_feedback = (
        state.get("gate_feedback", "") +
        f"\n\n## Summon Resolution\n{decision_text}\n\n"
        f"## Handback Instruction\n{handback}"
    )

    return {
        "gate_feedback": new_feedback,
        "briefing_package": updated_briefing,
        "summon_budget": budget - 1,
        "summons_used": used + 1,
        "events": [f"Summon resolved: {decision_text[:60]}"],
    }


def route_gate(state: FirmState) -> str:
    decision = state.get("gate_decision", "NEEDS_REVISION")
    if decision in ("APPROVED", "PHASE_COMPLETE"):
        return "phase_review"   # chamber checks artifacts before advancing or finishing
    elif decision == "FAILED":
        return "recruiter_spawn"
    else:
        rev = state.get("revision_count", 0)
        if state.get("force_escalation") and state.get("summon_budget", 0) > 0:
            ui.log_event("[yellow]Gate[/yellow] force escalation active — triggering summon")
            return "summon"
        if rev >= REVISION_CAP:
            ui.log_event(f"[red]Revision cap ({REVISION_CAP}) reached — forcing end[/red]")
            return "summarize"
        # Trigger reactive summon when deeply stuck and budget allows
        if rev >= _SUMMON_TRIGGER_DEPTH and state.get("summon_budget", 0) > 0:
            ui.log_event(
                f"[yellow]Gate[/yellow] stuck at revision {rev} — reactive summon trigger"
            )
            return "summon"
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

    g.add_node("router",                router_node)
    g.add_node("consult",               consult_node)
    g.add_node("quick_action",          quick_action_node)
    g.add_node("quick_verify",          quick_verify_node)
    g.add_node("quick_phase_summarize", quick_phase_summarize_node)
    g.add_node("manager_plan",          manager_plan_node)
    g.add_node("explore_and_research",  explore_and_research_node)
    g.add_node("deliberation",          deliberation_node)
    g.add_node("manager_plan_revision", manager_plan_revision_node)
    g.add_node("rejector_plan",         rejector_plan_node)
    g.add_node("recruiter_spawn",       recruiter_spawn_node)
    g.add_node("secretary",             secretary_node)
    g.add_node("workers",               workers_node)
    g.add_node("tripwire_check",        tripwire_check_node)
    g.add_node("summon",                summon_node)
    g.add_node("worker_verify",         worker_verify_node)
    g.add_node("worker_revise",         worker_revise_node)
    g.add_node("worker_targeted_assist", worker_targeted_assist_node)
    g.add_node("verify",                verify_node)
    g.add_node("gate",                  gate_node)
    g.add_node("phase_review",          phase_review_node)
    g.add_node("cleanup",               cleanup_node)
    g.add_node("advance_phase",         advance_phase_node)
    g.add_node("phase_summarize",       phase_summarize_node)
    g.add_node("drift_detector",        drift_detector_node)
    g.add_node("manager_refocus",       manager_refocus_node)
    g.add_node("phase_pivot",           phase_pivot_node)
    g.add_node("readme",                readme_node)
    g.add_node("summarize",             summarize_node)

    g.set_entry_point("router")

    # Router: classify task → DIRECT | CONSULT | QUICK | BUILD
    g.add_conditional_edges("router", route_router, {
        "end":          END,
        "consult":      "consult",
        "quick_action": "quick_action",
        "manager_plan": "manager_plan",
        "recruiter_spawn": "recruiter_spawn",
        "cleanup":      "cleanup",
    })
    g.add_conditional_edges("consult", route_consult, {
        "manager_plan": "manager_plan",
        "end":          END,
    })
    g.add_edge("quick_action", "quick_verify")
    g.add_edge("quick_verify", "quick_phase_summarize")
    g.add_edge("quick_phase_summarize", "summarize")

    # Initial plan: Manager → [Exploration + Research in parallel] → Chamber → Rejector
    g.add_edge("manager_plan",         "explore_and_research")
    g.add_edge("explore_and_research", "deliberation")
    g.add_edge("deliberation",         "rejector_plan")
    g.add_conditional_edges("rejector_plan", route_rejector_plan, {
        "recruiter_spawn":        "recruiter_spawn",
        "manager_plan_revision":  "manager_plan_revision",
    })
    # Revision path bypasses exploration+research+deliberation — straight back to Rejector
    g.add_edge("manager_plan_revision", "rejector_plan")

    # Execution: Recruiter → Secretary → Workers → tripwire_check → [summon | worker_verify]
    g.add_edge("recruiter_spawn", "secretary")
    g.add_edge("secretary",       "workers")
    g.add_edge("workers",         "tripwire_check")
    g.add_conditional_edges("tripwire_check", route_tripwire, {
        "verify":       "worker_verify",   # CLEAR — proceed to per-worker verify
        "summon":       "summon",          # TRIPWIRE hit — proactive summon
    })
    # After summon (proactive or reactive), replan with resolution artifact
    g.add_edge("summon", "manager_plan_revision")

    g.add_conditional_edges("worker_verify", route_worker_verify, {
        "verify":                 "verify",
        "worker_revise":          "worker_revise",
        "worker_targeted_assist": "worker_targeted_assist",
    })
    g.add_edge("worker_revise",           "worker_verify")
    g.add_edge("worker_targeted_assist",  "verify")
    g.add_edge("verify",          "gate")
    g.add_conditional_edges("gate", route_gate, {
        "phase_review":          "phase_review",      # APPROVED or PHASE_COMPLETE
        "manager_plan":          "manager_plan_revision",
        "recruiter_spawn":       "recruiter_spawn",
        "summarize":             "summarize",          # revision cap hit
        "summon":                "summon",             # reactive summon (deeply stuck)
    })

    # Chamber review: → [cleanup→advance/readme | manager_plan_revision for rework]
    g.add_conditional_edges("phase_review", route_phase_review, {
        "cleanup":               "cleanup",
        "readme":                "readme",        # APPROVED + both OK (no cleanup needed for final)
        "manager_plan_revision": "manager_plan_revision",
    })
    # After cleanup: advance phase or summarize (based on original gate decision)
    g.add_conditional_edges("cleanup", route_after_cleanup, {
        "advance_phase": "advance_phase",
        "readme":        "readme",
    })

    # Phase transition: advance → phase_summarize → drift_detector → [phase_pivot | manager_refocus]
    g.add_edge("advance_phase",   "phase_summarize")
    g.add_edge("phase_summarize", "drift_detector")
    g.add_conditional_edges("drift_detector", route_drift_detector, {
        "phase_pivot":    "phase_pivot",
        "manager_refocus": "manager_refocus",
    })
    g.add_edge("manager_refocus", "recruiter_spawn")

    g.add_conditional_edges("phase_pivot", route_phase_pivot, {
        "recruiter_spawn":       "recruiter_spawn",
        "manager_plan_revision": "manager_plan_revision",
    })
    g.add_edge("readme",    "summarize")
    g.add_edge("summarize", END)

    return g.compile()


GRAPH = build_graph()
