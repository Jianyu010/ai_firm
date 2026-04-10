import json as _json

from core.ollama_client import chat, load_prompt
from core.blackboard import read as read_blackboard
from core import firm_memory
from core.models import get_model

_SYSTEM = load_prompt("manager")

# Framing injected into every execution-phase call so the moderate model does
# not re-plan or improvise outside the Briefing Package.
_EXECUTION_FRAMING = (
    "## Execution Phase Framing\n"
    "The planning phase was conducted at a higher capability level. "
    "Your role is faithful execution, not re-planning. "
    "If you encounter a situation not covered by the plan or a tripwire condition, "
    "do not improvise — escalate.\n\n"
)


def _with_constitution(base_system: str) -> str:
    """Prefix the task constitution to a system prompt when one is active."""
    constitution = firm_memory.get_constitution()
    if not constitution:
        return base_system
    return f"## Task Constitution (read-only — do not modify)\n{constitution}\n\n---\n\n{base_system}"


def _execution_system(base_system: str) -> str:
    """Add execution framing + constitution to a system prompt."""
    return _with_constitution(_EXECUTION_FRAMING + base_system)


# ---------------------------------------------------------------------------
# Planning phase — runs on the strongest model (tier 1)
# ---------------------------------------------------------------------------

async def plan(task: str, workspace_scan: dict | None = None, firm_context: str = "") -> str:
    """Given a user task, produce a structured plan."""
    blackboard = read_blackboard()

    # Workstream 4C: Inject pending user directives
    pending = firm_memory.load_pending_directives()
    if pending:
        firm_context = f"{pending}\n\n---\n\n{firm_context}"

    workspace_section = ""
    if workspace_scan:
        if workspace_scan["has_existing_files"]:
            file_list = "\n".join(f"  {f}" for f in workspace_scan["file_list"])
            workspace_section = (
                f"## Workspace Contents ({workspace_scan['file_count']} files)\n"
                f"{file_list}\n"
            )
            tech_stack = workspace_scan.get("tech_stack", "")
            if tech_stack:
                workspace_section += f"\n## Detected Tech Stack\n{tech_stack}\n"
            entry_points = workspace_scan.get("entry_points", [])
            if entry_points:
                workspace_section += f"\n## Entry Points\n" + "\n".join(f"  {ep}" for ep in entry_points) + "\n"
            file_contents = workspace_scan.get("file_contents", {})
            if file_contents:
                workspace_section += "\n## Key File Contents\n"
                for rel_path, content in file_contents.items():
                    workspace_section += f"\n### {rel_path}\n```\n{content}\n```\n"
            if workspace_scan["readme"]:
                workspace_section += f"\n## README\n{workspace_scan['readme']}\n"
        else:
            workspace_section = "## Workspace Contents\n(empty — start from scratch)\n"

    messages = [
        {
            "role": "user",
            "content": (
                f"## Current Blackboard\n{blackboard}\n\n"
                f"{workspace_section}\n"
                f"{firm_context}"
                f"## Task\n{task}\n\n"
                "Assess the workspace, declare the project mode, then produce a plan."
            ),
        }
    ]
    result = await chat(get_model("manager"), _with_constitution(_SYSTEM), messages)
    firm_memory.mark_directives_processed()
    return result


async def refine(task: str, plan: str, deliberation: str, exploration_report: str = "") -> str:
    """Revise the initial plan based on assistant managers' deliberation consensus."""
    exploration_section = (
        f"## Alternative Approaches Explored\n{exploration_report}\n\n"
        if exploration_report else ""
    )
    messages = [
        {
            "role": "user",
            "content": (
                f"## Task\n{task}\n\n"
                f"## Your Initial Plan\n{plan}\n\n"
                f"{exploration_section}"
                f"## Assistant Managers' Deliberation\n{deliberation}\n\n"
                "Revise your plan to incorporate the valid concerns from both consensus sections. "
                "Update the Requirements section to reflect what was surfaced. "
                "Keep subtasks tight (1–4). Output the complete revised plan only."
            ),
        }
    ]
    return await chat(get_model("manager"), _with_constitution(_SYSTEM), messages)


_BRIEFING_SYSTEM = (
    "You are a senior technical architect completing the planning phase of a software project. "
    "Your job is to produce a structured Briefing Package that the execution manager will use "
    "to faithfully carry out this plan. Be specific and honest — the briefing is a contract.\n\n"
    "Output valid JSON matching exactly this schema:\n"
    "{\n"
    '  "rationale": "Why these design choices were made; what alternatives were rejected and why.",\n'
    '  "tripwires": ["Condition that would invalidate this plan and require escalation", ...],\n'
    '  "open_questions": ["Unresolved issue the chamber could not settle", ...],\n'
    '  "summon_budget": <integer between 1 and 5>\n'
    "}\n\n"
    "summon_budget is how many times the strong planning model may be recalled during execution "
    "(each recall is expensive — be conservative but realistic). "
    "tripwires should be concrete and checkable, not vague. "
    "Output ONLY the JSON object, no preamble."
)


async def produce_briefing_package(task: str, plan: str) -> dict:
    """Produce the Briefing Package at the end of planning. Runs on the strong model.

    Returns a dict with keys: rationale, tripwires, open_questions, summon_budget.
    Falls back to safe defaults if the model outputs malformed JSON.
    """
    messages = [
        {
            "role": "user",
            "content": (
                f"## Task\n{task}\n\n"
                f"## Final Plan\n{plan}\n\n"
                "Produce the Briefing Package JSON now."
            ),
        }
    ]
    raw = await chat(get_model("manager"), _BRIEFING_SYSTEM, messages)

    # Parse JSON — strip markdown fences if present
    import re as _re
    match = _re.search(r"\{.*\}", raw, _re.DOTALL)
    if match:
        try:
            return _json.loads(match.group())
        except _json.JSONDecodeError:
            pass

    # Safe fallback
    return {
        "rationale": raw[:500],
        "tripwires": [],
        "open_questions": [],
        "summon_budget": 2,
    }


# ---------------------------------------------------------------------------
# Execution phase — runs on the moderate model (tier 2)
# ---------------------------------------------------------------------------

async def replan(task: str, revision_feedback: str, chamber_feedback: str = "") -> str:
    """Re-plan after a NEEDS_REVISION gate decision. Runs on the execution model.

    chamber_feedback: structured Gate 2 chamber veto reasoning; when non-empty,
    appended as a separate section so the Manager explicitly addresses both Gate 1
    and Gate 2 concerns in the revision delta.
    """
    blackboard = read_blackboard()

    # Workstream 4C: Inject pending user directives
    pending = firm_memory.load_pending_directives()
    pending_section = f"{pending}\n\n---\n\n" if pending else ""

    chamber_section = (
        f"## Gate 2 Chamber Objections\n{chamber_feedback}\n\n"
        if chamber_feedback else ""
    )

    messages = [
        {
            "role": "user",
            "content": (
                f"{pending_section}"
                f"## Current Blackboard\n{blackboard}\n\n"
                f"## Original Task\n{task}\n\n"
                f"## Gate Revision Feedback\n{revision_feedback}\n\n"
                f"{chamber_section}"
                "Produce a revised plan that addresses every specific issue in the Gate feedback"
                + (" and the Gate 2 Chamber Objections" if chamber_feedback else "")
                + ".\n\n"
                "IMPORTANT: Your plan MUST contain a section exactly like this:\n\n"
                "## REVISION DELTA — DO NOT SUMMARIZE\n"
                "List each specific issue from the Gate feedback as a numbered item. "
                + ("Also list each Gate 2 chamber objection and how it is addressed. " if chamber_feedback else "")
                + "For each item, name the file and the exact fix required. "
                "Workers will receive this section verbatim — be precise.\n\n"
                "Then include the full plan structure below the REVISION DELTA section."
            ),
        }
    ]
    result = await chat(get_model("manager_execution"), _execution_system(_SYSTEM), messages)
    firm_memory.mark_directives_processed()
    return result


_README_SYSTEM = """You are a senior technical writer and project manager. Write thorough, user-friendly README files in Markdown.

A good README covers:
- What the project is and what it does (with brief motivation)
- Requirements and dependencies (Python version, packages)
- Installation instructions (exact commands)
- How to run it (exact command or double-click instructions)
- Features and usage examples
- File structure (what each file does)
- Edge cases and known limitations
- Any configuration or customisation options

Write for a non-expert user who has never seen this project. Be specific — name actual files, actual commands, actual package names. Do not use placeholders."""


async def write_readme(
    task: str,
    plan: str,
    all_worker_results: list[dict],
    workspace_scan: dict | None = None,
) -> str:
    """Generate a thorough README.md for the completed project."""
    if workspace_scan and workspace_scan.get("has_existing_files"):
        file_list = "\n".join(f"  {f}" for f in workspace_scan.get("file_list", []))
        tech_stack = workspace_scan.get("tech_stack", "")
        entry_points = workspace_scan.get("entry_points", [])
        file_contents = workspace_scan.get("file_contents", {})

        files_section = f"## Actual Workspace Files\n{file_list}\n"
        if tech_stack:
            files_section += f"\n## Tech Stack\n{tech_stack}\n"
        if entry_points:
            files_section += "\n## Entry Points\n" + "\n".join(f"  {ep}" for ep in entry_points) + "\n"
        if file_contents:
            files_section += "\n## Key File Contents\n"
            for rel_path, content in file_contents.items():
                files_section += f"\n### {rel_path}\n```\n{content}\n```\n"
    else:
        files_summary = []
        for r in all_worker_results:
            sb = r.get("sandbox", {})
            if sb.get("files_created"):
                files_summary.append(f"- {r['title']}: {', '.join(sb['files_created'])}")
        files_section = "## Files Produced\n" + ("\n".join(files_summary) if files_summary else "(see workspace)")

    messages = [
        {
            "role": "user",
            "content": (
                f"## Original Task\n{task}\n\n"
                f"## Project Plan\n{plan}\n\n"
                f"{files_section}\n\n"
                "Write a thorough README.md for this project based on the ACTUAL files shown above. "
                "Be specific about the real entry point, real dependencies, and real tech stack. "
                "Output only the Markdown content — no preamble, no explanation."
            ),
        }
    ]
    return await chat(get_model("manager_execution"), _README_SYSTEM, messages)


_TARGETED_ASSIST_SYSTEM = (
    "You are a senior software architect providing targeted debugging assistance. "
    "A worker agent has failed automated code verification multiple times with the same error. "
    "Provide ONE concrete, actionable implementation fix — not a plan, not an overview. "
    "Name the exact function to change, the exact import to add, or the exact API to use. "
    "Limit your response to 200 words."
)


async def targeted_assist(role_title: str, error: str, code_summary: str) -> str:
    """Single focused Manager call when a worker exhausts its verify-revise loop."""
    messages = [
        {
            "role": "user",
            "content": (
                f"Worker role: {role_title}\n\n"
                f"Verification error (exact trace):\n{error}\n\n"
                f"Worker's last output summary:\n{code_summary}\n\n"
                "Provide a concrete implementation hint to fix this specific error. "
                "Do not rewrite the plan. Give the exact fix — function name, line pattern, import, or API call."
            ),
        }
    ]
    return await chat(get_model("manager_execution"), _TARGETED_ASSIST_SYSTEM, messages)


async def review(
    plan: str,
    worker_results: list[dict],
    verification_report: list[dict] | None = None,
    current_phase: int = 1,
    revision_count: int = 0,
) -> str:
    """Gate review: evaluate current phase results against the phase milestone."""
    parts = []
    for r in worker_results:
        section = f"### {r['role_id']} ({r['title']})\n{r['output']}"
        sb = r.get("sandbox")
        if sb and sb.get("files_created"):
            section += f"\nFiles written: {', '.join(sb['files_created'])}"
        parts.append(section)
    results_text = "\n\n".join(parts)

    verify_text = ""
    if verification_report:
        sections = []
        for v in verification_report:
            checks = " | ".join(v.get("checks", []))
            content_preview = v.get("content", "")
            sections.append(
                f"### {v['file']}\n"
                f"Checks: {checks}\n"
                f"```\n{content_preview}\n```"
            )
        verify_text = "\n\n## Actual File Contents & Verification Results\n" + "\n\n".join(sections)

    pressure = ""
    if revision_count >= 5:
        pressure = (
            f"\n\nMANDATORY: This phase has already been revised {revision_count} time(s). "
            "Do not output [NEEDS_REVISION]. "
            "If this phase is sufficient to move forward, output [PHASE_COMPLETE]. "
            "If this is the final phase and the overall success criteria are met, output [APPROVED]. "
            "If the milestone is still not met in a way that blocks progress, output [FAILED]."
        )
    elif revision_count >= 3:
        pressure = (
            f"\n\nNOTE: Workers have revised this phase {revision_count} time(s). "
            "Approve unless there is a critical functional blocker preventing core use. "
            "Minor polish issues, style concerns, or non-blocking edge cases should not trigger another revision."
        )

    messages = [
        {
            "role": "user",
            "content": (
                f"## Full Plan\n{plan}\n\n"
                f"## Currently Reviewing: Phase {current_phase}\n"
                f"Check whether Phase {current_phase}'s milestone (as defined in the plan) is met.\n\n"
                f"## Worker Summaries\n{results_text}"
                f"{verify_text}\n\n"
                "Use the actual file contents and verification results. "
                "If this phase's milestone is met and more phases remain, output [PHASE_COMPLETE]. "
                "If this is the final phase and all success criteria are met, output [APPROVED]. "
                "Otherwise output [NEEDS_REVISION] or [FAILED]."
                f"{pressure}"
            ),
        }
    ]
    # Workstream 4C: Inject pending user directives into review
    pending = firm_memory.load_pending_directives()
    if pending:
        messages[0]["content"] = f"{pending}\n\n---\n\n" + messages[0]["content"]

    result = await chat(get_model("manager_execution"), _execution_system(_SYSTEM), messages)
    firm_memory.mark_directives_processed()
    return result


# ---------------------------------------------------------------------------
# Summon machinery
# ---------------------------------------------------------------------------

_ESCALATION_PACKET_SYSTEM = (
    "You are an execution manager who is stuck and needs to escalate to the planning council. "
    "Produce an Escalation Packet that clearly explains the deadlock. "
    "Output valid JSON matching exactly this schema:\n"
    "{\n"
    '  "relevant_plan_section": "Exact quote or summary of the plan section that is blocked",\n'
    '  "unmet_acceptance_criteria": ["criterion that is not yet met", ...],\n'
    '  "delta_log": "What changed (or did not change) across revision cycles",\n'
    '  "manager_hypothesis": "Your specific, falsifiable theory of why the plan is stuck"\n'
    "}\n\n"
    "manager_hypothesis MUST be specific and non-trivial. "
    "Vague answers like 'workers are not following instructions' will be rejected. "
    "Output ONLY the JSON object."
)


async def produce_escalation_packet(
    task: str,
    plan: str,
    gate_feedback: str,
    worker_results: list[dict],
    revision_count: int,
) -> dict:
    """Execution manager builds an Escalation Packet before a summon can be approved."""
    worker_summaries = "\n".join(
        f"- {r['role_id']}: {r.get('output', '')[:200]}" for r in worker_results[-5:]
    )
    messages = [
        {
            "role": "user",
            "content": (
                f"## Task\n{task}\n\n"
                f"## Plan\n{plan}\n\n"
                f"## Gate Feedback (latest)\n{gate_feedback}\n\n"
                f"## Last Worker Outputs\n{worker_summaries}\n\n"
                f"## Revision Count\n{revision_count}\n\n"
                "Produce the Escalation Packet JSON now."
            ),
        }
    ]
    raw = await chat(get_model("manager_execution"), _ESCALATION_PACKET_SYSTEM, messages)

    import re as _re
    match = _re.search(r"\{.*\}", raw, _re.DOTALL)
    if match:
        try:
            return _json.loads(match.group())
        except _json.JSONDecodeError:
            pass

    return {
        "relevant_plan_section": "(parse failed)",
        "unmet_acceptance_criteria": [gate_feedback[:200]],
        "delta_log": f"Stuck after {revision_count} revisions",
        "manager_hypothesis": raw[:300],
    }


_RESOLUTION_SYSTEM = (
    "You are being consulted on a specific escalated issue from the execution manager. "
    "Do not re-evaluate the overall plan unless a tripwire condition is met. "
    "Focus only on resolving the specific escalation described.\n\n"
    "Output valid JSON matching exactly this schema:\n"
    "{\n"
    '  "decision": "What should be done to unblock execution",\n'
    '  "updated_rationale": "Did the original plan hold? What changed and why?",\n'
    '  "updated_tripwires": ["Any new failure modes or conditions identified", ...],\n'
    '  "handback": "Explicit instruction: Manager may now proceed with X."\n'
    "}\n\n"
    "Output ONLY the JSON object."
)


async def resolve_escalation(
    task: str,
    plan: str,
    briefing_package: dict,
    escalation_packet: dict,
) -> dict:
    """Strong model (tier 1) resolves an escalated deadlock. Returns a Resolution Artifact."""
    messages = [
        {
            "role": "user",
            "content": (
                f"## Task\n{task}\n\n"
                f"## Plan\n{plan}\n\n"
                f"## Original Briefing Package\n"
                f"Rationale: {briefing_package.get('rationale', '')}\n"
                f"Tripwires: {briefing_package.get('tripwires', [])}\n"
                f"Open Questions: {briefing_package.get('open_questions', [])}\n\n"
                f"## Escalation Packet\n"
                f"Relevant Plan Section: {escalation_packet.get('relevant_plan_section', '')}\n"
                f"Unmet Criteria: {escalation_packet.get('unmet_acceptance_criteria', [])}\n"
                f"Delta Log: {escalation_packet.get('delta_log', '')}\n"
                f"Manager Hypothesis: {escalation_packet.get('manager_hypothesis', '')}\n\n"
                "Produce the Resolution Artifact JSON now."
            ),
        }
    ]
    raw = await chat(get_model("manager"), _RESOLUTION_SYSTEM, messages)

    import re as _re
    match = _re.search(r"\{.*\}", raw, _re.DOTALL)
    if match:
        try:
            return _json.loads(match.group())
        except _json.JSONDecodeError:
            pass

    return {
        "decision": raw[:400],
        "updated_rationale": "(parse failed)",
        "updated_tripwires": [],
        "handback": raw[:200],
    }
