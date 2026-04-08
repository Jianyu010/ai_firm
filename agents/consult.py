"""
Consult agent: single-pass Manager-style assessment for CONSULT-tier tasks.
Produces a structured recommendation without running the full planning pipeline.
"""
from core.ollama_client import chat
from core.models import get_model
_SYSTEM = (
    "You are a senior product and engineering consultant. "
    "Given a task and an existing project scan, produce a structured recommendation. "
    "Use exactly these three sections:\n\n"
    "## Assessment\n(What is being asked and what already exists)\n\n"
    "## Suggestion\n(Your concrete recommendation — be specific and actionable)\n\n"
    "## Continue to full build?\n(Briefly state whether you recommend proceeding to full implementation)"
)


async def consult(task: str, workspace_scan: dict) -> str:
    """Run a single consult pass and return the formatted recommendation."""
    ws_text = ""
    if workspace_scan and workspace_scan.get("has_existing_files"):
        file_list = "\n".join(f"  {f}" for f in workspace_scan.get("file_list", [])[:20])
        stack = workspace_scan.get("tech_stack", "")
        ws_text = (
            f"\n\n## Existing Project\n"
            f"Files: {workspace_scan.get('file_count', 0)} | Stack: {stack}\n"
            f"{file_list}"
        )
    return await chat(get_model("consult"), _SYSTEM, [
        {"role": "user", "content": f"## Task\n{task}{ws_text}"}
    ])
