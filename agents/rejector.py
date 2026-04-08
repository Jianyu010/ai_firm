from core.ollama_client import chat, load_prompt
from core import firm_memory
from core.models import get_model
_SYSTEM = load_prompt("rejector")


def _system() -> str:
    constitution = firm_memory.get_constitution()
    if not constitution:
        return _SYSTEM
    return f"## Task Constitution (read-only)\n{constitution}\n\n---\n\n{_SYSTEM}"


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


_REQUIRED_MARKERS = ["### Phases", "[milestone:", "### Success Criteria", "### Requirements"]


def _structural_check(plan: str) -> bool:
    return all(marker in plan for marker in _REQUIRED_MARKERS)


async def review_plan(task: str, plan: str, challenge_count: int = 0) -> tuple[str, str]:
    """Review a Manager plan. Returns (decision, feedback)."""
    if _structural_check(plan) and challenge_count == 0:
        return (
            "APPROVED",
            "[STRUCTURAL_FAST_PASS] Plan structurally complete — all required markers present.",
        )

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
    raw = await chat(get_model("rejector"), _system(), messages)
    return _parse(raw)


_ESCALATION_REVIEW_SYSTEM = (
    "You are the Rejector, a quality gate for escalation requests. "
    "The execution manager wants to summon the strong planning model. "
    "Your job is to decide whether the manager_hypothesis is specific, non-trivial, "
    "and genuinely requires the strong model — or whether the manager can resolve it independently.\n\n"
    "Output [APPROVED] if the escalation is legitimate and the hypothesis is specific.\n"
    "Output [REJECT] if the hypothesis is vague, trivial, or the manager should try again independently.\n"
    "Follow with a one-sentence reason."
)


async def validate_escalation_packet(escalation_packet: dict) -> tuple[str, str]:
    """Validate an Escalation Packet before permitting a summon.

    Returns (decision, reason) where decision is 'APPROVED' or 'REJECT'.
    Forcing the manager to articulate a non-trivial hypothesis often resolves
    deadlocks without needing the strong model at all.
    """
    hypothesis = escalation_packet.get("manager_hypothesis", "")

    # Fast-reject trivially vague hypotheses without spending a model call
    _VAGUE_PATTERNS = (
        "workers are not following",
        "unclear requirements",
        "model is not capable",
        "unknown reason",
        "not sure why",
        "cannot determine",
    )
    if not hypothesis or any(p in hypothesis.lower() for p in _VAGUE_PATTERNS):
        return (
            "REJECT",
            "manager_hypothesis is too vague — must articulate a specific, falsifiable theory.",
        )

    messages = [
        {
            "role": "user",
            "content": (
                f"## Escalation Packet\n"
                f"Relevant Plan Section: {escalation_packet.get('relevant_plan_section', '')}\n"
                f"Unmet Criteria: {escalation_packet.get('unmet_acceptance_criteria', [])}\n"
                f"Delta Log: {escalation_packet.get('delta_log', '')}\n"
                f"Manager Hypothesis: {hypothesis}\n\n"
                "Is this escalation legitimate? Output [APPROVED] or [REJECT] followed by one sentence."
            ),
        }
    ]
    raw = await chat(get_model("rejector"), _ESCALATION_REVIEW_SYSTEM, messages)

    if "[APPROVED]" in raw:
        return "APPROVED", raw.replace("[APPROVED]", "").strip()[:200]
    return "REJECT", raw.replace("[REJECT]", "").strip()[:200]


