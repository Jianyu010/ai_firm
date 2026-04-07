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


async def _consolidate(roles: list[dict], allowed_models: list[dict] | None = None) -> list[dict]:
    """
    Second-pass: merge redundant or overlapping roles from the initial draft.
    Only fires when the initial draft has more than 3 roles.
    Returns the original list unchanged if the LLM produces an equal or larger set.
    """
    if len(roles) <= 3:
        return roles

    model_section = (
        f"\n\n{format_for_recruiter(allowed_models)}"
        if allowed_models
        else ""
    )
    raw_roles = json.dumps(roles, indent=2)
    messages = [
        {
            "role": "user",
            "content": (
                f"Here is a draft team of {len(roles)} roles:\n\n{raw_roles}\n\n"
                "Merge any roles that are redundant, overlapping, or could be done "
                "sequentially by one worker. Do NOT merge roles that genuinely require "
                "different models or truly parallel execution.\n"
                "When merging, combine the tasks and output_format descriptions into "
                "the surviving role. Update receives_from to reflect any merges.\n"
                f"{model_section}\n\n"
                "Output only the consolidated JSON array."
            ),
        }
    ]
    raw = await chat(MODEL, _SYSTEM, messages)
    consolidated = _parse_roles(raw)
    # Safety: if LLM hallucinated extras or returned nothing useful, keep original
    if not consolidated or len(consolidated) >= len(roles):
        return roles
    return consolidated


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
    roles = await _consolidate(roles, allowed_models)
    return roles
