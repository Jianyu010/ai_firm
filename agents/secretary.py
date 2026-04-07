"""
Secretary — sharpens Recruiter role specs before workers receive them.
Single-pass, no discussion, no veto. Just clearer wording.
"""
import json
import re
from core.ollama_client import chat, load_prompt

MODEL = "qwen2.5-coder:32b"   # reliable structured output
_SYSTEM = load_prompt("secretary")


def _parse_roles(raw: str, original: list[dict]) -> list[dict]:
    """Parse JSON from Secretary output, falling back to original roles on failure."""
    text = raw.strip()

    # Try direct parse
    try:
        result = json.loads(text)
        if isinstance(result, list) and len(result) == len(original):
            return result
    except json.JSONDecodeError:
        pass

    # Try extracting from markdown code block
    match = re.search(r"```(?:json)?\s*(\[.*?\])\s*```", text, re.DOTALL)
    if match:
        try:
            result = json.loads(match.group(1))
            if isinstance(result, list) and len(result) == len(original):
                return result
        except json.JSONDecodeError:
            pass

    # Try bare JSON array anywhere in the text
    match = re.search(r"(\[.*\])", text, re.DOTALL)
    if match:
        try:
            result = json.loads(match.group(1))
            if isinstance(result, list) and len(result) == len(original):
                return result
        except json.JSONDecodeError:
            pass

    # Fallback: return original roles unchanged
    print(f"[Secretary] WARNING: could not parse output — using original roles. Raw:\n{raw[:300]}")
    return original


async def clarify(roles: list[dict]) -> list[dict]:
    """
    Takes role specs from the Recruiter and sharpens task/output_format wording.
    Returns the same roles with improved field text. Never changes structure or intent.
    Falls back to original roles if LLM output is unparseable.
    """
    if not roles:
        return roles

    roles_json = json.dumps(roles, indent=2)
    messages = [
        {
            "role": "user",
            "content": (
                f"## Role Specs\n```json\n{roles_json}\n```\n\n"
                "Sharpen the task and output_format fields to be specific and precise. "
                "Return only the improved JSON array."
            ),
        }
    ]
    raw = await chat(MODEL, _SYSTEM, messages)
    return _parse_roles(raw, original=roles)
