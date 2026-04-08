from core.ollama_client import chat, load_prompt
from core.models import get_model
_SYSTEM = load_prompt("scenario_explorer")


async def explore(task: str, plan: str) -> str:
    """Generate 3 alternative design approaches to seed the deliberation chamber."""
    messages = [
        {
            "role": "user",
            "content": (
                f"## Task\n{task}\n\n"
                f"## Manager's Initial Plan\n{plan}\n\n"
                "Generate 3 alternative design approaches as seed options for the deliberation chamber. "
                "Output only the structured report."
            ),
        }
    ]
    return await chat(get_model("scenario_explorer"), _SYSTEM, messages)
