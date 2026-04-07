from core.ollama_client import chat, load_prompt
from core.blackboard import read as read_blackboard

MODEL = "llama3.3:70b"
_SYSTEM = load_prompt("manager")


async def plan(task: str, workspace_scan: dict | None = None) -> str:
    """Given a user task, produce a structured plan."""
    blackboard = read_blackboard()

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
                f"## Task\n{task}\n\n"
                "Assess the workspace, declare the project mode, then produce a plan."
            ),
        }
    ]
    return await chat(MODEL, _SYSTEM, messages)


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
    return await chat(MODEL, _SYSTEM, messages)


async def replan(task: str, revision_feedback: str) -> str:
    """Re-plan after a NEEDS_REVISION gate decision."""
    blackboard = read_blackboard()
    messages = [
        {
            "role": "user",
            "content": (
                f"## Current Blackboard\n{blackboard}\n\n"
                f"## Original Task\n{task}\n\n"
                f"## Revision Feedback\n{revision_feedback}\n\n"
                "Produce a revised plan addressing the feedback."
            ),
        }
    ]
    return await chat(MODEL, _SYSTEM, messages)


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
    # Build file list from actual workspace scan (preferred) or worker reports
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
    return await chat(MODEL, _README_SYSTEM, messages)


async def review(
    plan: str,
    worker_results: list[dict],
    verification_report: list[dict] | None = None,
    current_phase: int = 1,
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
            ),
        }
    ]
    return await chat(MODEL, _SYSTEM, messages)
