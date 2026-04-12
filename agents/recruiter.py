import json
import re
from core.ollama_client import chat, load_prompt
from core.models import format_for_recruiter, get_model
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



async def respawn_failed(
    failed_role: dict,
    error: str,
    plan: str,
    allowed_models: list[dict] | None = None,
) -> dict | None:
    """
    Given a role that failed and its error message, produce a corrected single role spec.
    Returns None if a fix cannot be determined.
    Common fixes attempted by the LLM:
    - model doesn't support tools → switch to qwen2.5-coder:32b
    - task too complex → simplify or narrow scope
    - dependency missing → fix receives_from
    """
    model_section = (
        f"\n\n{format_for_recruiter(allowed_models)}"
        if allowed_models
        else ""
    )
    messages = [
        {
            "role": "user",
            "content": (
                f"## Plan\n{plan}\n\n"
                f"## Failed Role\n{json.dumps(failed_role, indent=2)}\n\n"
                f"## Error\n{error}\n\n"
                f"{model_section}\n\n"
                "This worker failed with the above error. Produce a single corrected role spec "
                "that addresses the failure. Common fixes:\n"
                "- If the model does not support tools, switch to `qwen2.5-coder:32b`\n"
                "- If the task is too broad, narrow or simplify the scope\n"
                "- If there is a dependency issue, fix `receives_from`\n\n"
                "Output only a single JSON object (not an array). Keep the same `role_id`."
            ),
        }
    ]
    raw = await chat(get_model("recruiter"), _SYSTEM, messages)

    # Try parsing as single object first, then as array[0]
    for attempt in (raw.strip(), ):
        try:
            obj = json.loads(attempt)
            if isinstance(obj, dict) and "role_id" in obj:
                return obj
            if isinstance(obj, list) and obj and isinstance(obj[0], dict):
                return obj[0]
        except json.JSONDecodeError:
            pass

    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if match:
        try:
            obj = json.loads(match.group())
            if isinstance(obj, dict) and "role_id" in obj:
                return obj
        except json.JSONDecodeError:
            pass

    return None  # Recruiter couldn't produce a fix — escalate to Manager


async def spawn(
    plan: str,
    phase: int = 1,
    allowed_models: list[dict] | None = None,
    resume_brief: str = "",
) -> list[dict]:
    """Read the plan and return role specs for the given phase."""
    resume_section = f"## Resume Brief\n{resume_brief}\n\n" if resume_brief else ""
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
                f"{resume_section}"
                f"## Current Phase\nYou are staffing **Phase {phase}** only. "
                f"Spawn workers only for the subtasks listed under Phase {phase}. "
                f"Do not staff work from other phases."
                f"{model_section}\n\n"
                "Output only the JSON array."
            ),
        }
    ]
    raw = await chat(get_model("recruiter"), _SYSTEM, messages)
    return _parse_roles(raw)
