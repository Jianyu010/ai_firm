"""
Secretary — sharpens Recruiter role specs before workers receive them.
Single-pass, no discussion, no veto. Just clearer wording.
"""
import json
import re
from core.ollama_client import chat, load_prompt

from core.models import get_model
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


async def clarify(roles: list[dict], gate_feedback: str = "", resume_brief: str = "") -> list[dict]:
    """
    Takes role specs from the Recruiter and sharpens task/output_format wording.
    When gate_feedback is provided (revision cycle), maps each specific Gate issue
    to the role(s) responsible for fixing it.
    Returns the same roles with improved field text. Never changes structure or intent.
    Falls back to original roles if LLM output is unparseable.
    """
    if not roles:
        return roles

    roles_json = json.dumps(roles, indent=2)
    resume_section = f"\n## Resume Brief\n{resume_brief}\n" if resume_brief else ""
    gate_section = (
        f"\n\n## Gate Rejection Feedback (revision cycle — inject fixes into relevant roles)\n"
        f"{gate_feedback}\n\n"
        f"For each issue in the Gate feedback, identify which role is responsible and append "
        f"a specific 'MUST FIX:' line to that role's task field. Do not add fixes to unrelated roles."
        if gate_feedback else ""
    )
    messages = [
        {
            "role": "user",
            "content": (
                f"## Role Specs\n```json\n{roles_json}\n```\n"
                f"{resume_section}"
                f"{gate_section}\n\n"
                "Sharpen the task and output_format fields to be specific and precise. "
                "Return only the improved JSON array."
            ),
        }
    ]
    raw = await chat(get_model("secretary"), _SYSTEM, messages)
    return _parse_roles(raw, original=roles)
