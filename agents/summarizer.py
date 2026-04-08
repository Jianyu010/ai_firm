from core.ollama_client import chat, load_prompt
from core import blackboard
from core.models import get_model
_SYSTEM = load_prompt("summarizer")

_CONDENSE_SYSTEM = (
    "You are a plan condenser. Given a verbose Manager plan, output a compact version "
    "that fits in 8 lines or fewer. Keep the goal, subtasks (one bullet each), and success "
    "criteria. Drop headers, padding, and commentary. Output only the condensed plan — "
    "no preamble, no explanation.\n\n"
    "CRITICAL EXCEPTION: If the plan contains a section starting with "
    "'## REVISION DELTA', you MUST copy that entire section verbatim at the top of your "
    "output before the condensed plan. Do not summarize or abbreviate it."
)

_REVISION_DELTA_MARKER = "## REVISION DELTA"


def _extract_revision_delta(plan: str) -> tuple[str, str]:
    """
    Split plan into (revision_delta_section, rest).
    Returns ("", plan) if no REVISION DELTA section found.
    """
    if _REVISION_DELTA_MARKER not in plan:
        return "", plan
    idx = plan.index(_REVISION_DELTA_MARKER)
    # Find where this section ends (next ## heading or end of string)
    rest_after = plan[idx + len(_REVISION_DELTA_MARKER):]
    next_heading = -1
    for i, line in enumerate(rest_after.splitlines()):
        if i > 0 and line.startswith("## ") and _REVISION_DELTA_MARKER.lstrip("# ") not in line:
            # join lines up to this point to find character offset
            next_heading = len("\n".join(rest_after.splitlines()[:i])) + 1
            break
    if next_heading == -1:
        delta = plan[idx:]
        rest = plan[:idx].rstrip()
    else:
        delta = plan[idx: idx + len(_REVISION_DELTA_MARKER) + next_heading]
        rest = plan[:idx].rstrip() + "\n" + plan[idx + len(_REVISION_DELTA_MARKER) + next_heading:]
    return delta.strip(), rest.strip()


async def condense_plan(plan: str) -> str:
    """Compress a verbose Manager plan into a compact ≤8-line summary.
    Preserves any REVISION DELTA section verbatim — it must reach workers intact."""
    delta, rest = _extract_revision_delta(plan)
    messages = [{"role": "user", "content": f"Condense this plan:\n\n{rest}"}]
    condensed = await chat(get_model("summarizer"), _CONDENSE_SYSTEM, messages)
    if delta:
        return f"{delta}\n\n{condensed}"
    return condensed


async def update(events: list[str], silent: bool = False) -> str:
    """
    Compress recent events into the blackboard.
    silent=True: runs as a background savepoint — result written to disk only,
    nothing displayed. This is the normal call path during worker execution.
    Returns the new blackboard content.
    """
    current = blackboard.read()
    events_text = "\n".join(f"- {e}" for e in events)

    messages = [
        {
            "role": "user",
            "content": (
                f"## Current Blackboard\n{current}\n\n"
                f"## Recent Events\n{events_text}\n\n"
                "Update the blackboard to reflect the current project state."
            ),
        }
    ]
    new_content = await chat(get_model("summarizer"), _SYSTEM, messages)
    blackboard.write(new_content)
    return new_content
