from core.ollama_client import chat, load_prompt
from core import blackboard

MODEL = "llama3.1:8b"
_SYSTEM = load_prompt("summarizer")

_CONDENSE_SYSTEM = (
    "You are a plan condenser. Given a verbose Manager plan, output a compact version "
    "that fits in 8 lines or fewer. Keep the goal, subtasks (one bullet each), and success "
    "criteria. Drop headers, padding, and commentary. Output only the condensed plan — "
    "no preamble, no explanation."
)


async def condense_plan(plan: str) -> str:
    """Compress a verbose Manager plan into a compact ≤8-line summary."""
    messages = [{"role": "user", "content": f"Condense this plan:\n\n{plan}"}]
    return await chat(MODEL, _CONDENSE_SYSTEM, messages)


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
    new_content = await chat(MODEL, _SYSTEM, messages)
    blackboard.write(new_content)
    return new_content
