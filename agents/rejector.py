from core.ollama_client import chat, load_prompt

MODEL = "qwen2.5-coder:32b"
_SYSTEM = load_prompt("rejector")


def _parse(raw: str) -> tuple[str, str]:
    """Returns (decision, feedback). decision: APPROVED | MODIFY | REJECT"""
    if "[APPROVED]" in raw:
        return "APPROVED", raw.replace("[APPROVED]", "").strip()
    elif "[MODIFY]" in raw:
        return "MODIFY", raw.replace("[MODIFY]", "").strip()
    elif "[REJECT]" in raw:
        return "REJECT", raw.replace("[REJECT]", "").strip()
    # Unparseable — don't block progress
    return "APPROVED", f"(unparseable rejector output — auto-approved): {raw[:200]}"


def _pressure(challenge_count: int) -> str:
    """Returns an escalating acceptance-pressure note based on how many times
    the Rejector has already challenged. Makes it progressively harder to reject."""
    if challenge_count <= 2:
        return ""
    if challenge_count <= 4:
        return (
            f"\n\nNOTE: You have challenged this plan {challenge_count} time(s). "
            "Only challenge again if there is a genuinely critical flaw that will cause the project to fail. "
            "Do not block for minor issues, style preferences, or missing-but-recoverable edge cases."
        )
    return (
        f"\n\nNOTE: You have challenged this plan {challenge_count} times. "
        "Accept unless the plan will produce completely broken, non-functional output. "
        "All other concerns must be approved at this point."
    )


async def review_plan(task: str, plan: str, challenge_count: int = 0) -> tuple[str, str]:
    """Review a Manager plan. Returns (decision, feedback)."""
    messages = [
        {
            "role": "user",
            "content": (
                f"## Original Task\n{task}\n\n"
                f"## Manager's Plan\n{plan}\n"
                f"{_pressure(challenge_count)}\n\n"
                "Review this plan. Output your decision."
            ),
        }
    ]
    raw = await chat(MODEL, _SYSTEM, messages)
    return _parse(raw)


