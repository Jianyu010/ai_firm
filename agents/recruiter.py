import json
import re
from core.ollama_client import chat, load_prompt
from core.models import format_for_recruiter

MODEL = "llama3.3:70b"
_SYSTEM = load_prompt("recruiter")


def _parse_roles(raw: str) -> list[dict]:
    """Extract JSON array from LLM output robustly."""
    # Try direct parse first
    try:
        result = json.loads(raw.strip())
        if isinstance(result, list):
            return result
    except json.JSONDecodeError:
        pass

    # Try extracting from a markdown code block
    match = re.search(r"```(?:json)?\s*(\[.*?\])\s*```", raw, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(1))
        except json.JSONDecodeError:
            pass

    # Try finding a bare JSON array anywhere in the text
    match = re.search(r"(\[.*\])", raw, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(1))
        except json.JSONDecodeError:
            pass

    # Fallback: single generic coder role
    print(f"[Recruiter] WARNING: could not parse JSON from output. Using fallback role.\nRaw output:\n{raw[:500]}")
    return [
        {
            "role_id": "general_coder",
            "title": "General Coder",
            "backstory": "You are an expert software engineer. You write clean, well-structured code with clear comments.",
            "model": "qwen2.5-coder:32b",
            "task": "Complete the task as described.",
            "output_format": "Complete, runnable code with a __main__ block.",
        }
    ]


async def spawn(plan: str, phase: int = 1, allowed_models: list[dict] | None = None) -> list[dict]:
    """Read the plan and return role specs for the given phase."""
    model_section = (
        f"\n\n{format_for_recruiter(allowed_models)}"
        if allowed_models
        else ""
    )
    messages = [
        {
            "role": "user",
            "content": (
                f"## Manager's Plan\n{plan}\n\n"
                f"## Current Phase\nYou are staffing **Phase {phase}** only. "
                f"Spawn workers only for the subtasks listed under Phase {phase}. "
                f"Do not staff work from other phases."
                f"{model_section}\n\n"
                "Output only the JSON array."
            ),
        }
    ]
    raw = await chat(MODEL, _SYSTEM, messages)
    roles = _parse_roles(raw)
    return roles
