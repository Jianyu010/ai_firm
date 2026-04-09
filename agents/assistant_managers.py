"""
Two-agent deliberation chamber: Product Champion + Technical Perfectionist.
Different models to ensure genuine cognitive diversity, not echo-chamber agreement.
Runs until both agents output their CONSENSUS label in the same round (max 8 rounds).
Each non-final round requires proposing at least one new "what if" alternative.
"""
import asyncio
from core.ollama_client import chat, load_prompt
from core.models import get_model
MAX_ROUNDS    = 8

_PRODUCT_SYSTEM = load_prompt("product_champion")
_TECH_SYSTEM    = load_prompt("tech_perfectionist")


async def _speak(
    system: str,
    model: str,
    role: str,   # "product" | "tech"
    task: str,
    plan: str,
    transcript: str,
    scenarios: str,
    research: str,
    round_num: int,
    force_final: bool,
) -> str:
    content = f"## Task\n{task}\n\n## Current Plan\n{plan}\n\n"
    if scenarios:
        content += f"## Seed Approaches\n{scenarios}\n\n"
    if research:
        content += f"## Competitor Research\n{research}\n\n"
    if transcript:
        content += f"## Discussion So Far\n{transcript}\n\n"

    if force_final:
        content += (
            "Final round — the discussion must now converge. "
            "Begin your response with your CONSENSUS label (`PRODUCT CONSENSUS:` or `TECH CONSENSUS:`), "
            "then list the definitive requirements that must be added to the plan."
        )
    elif round_num == 1:
        if role == "product":
            content += (
                "Assume this plan fails. From a product and user perspective, explain specifically "
                "why it will fail. Be concrete."
            )
        else:
            content += (
                "Assume this plan fails. From an implementation and technical perspective, explain "
                "specifically why it will fail. Be concrete."
            )
    else:
        content += (
            "Given the failure modes identified, propose a concrete revision to the plan that addresses them. "
            "If you agree with the direction emerging from the discussion, begin your response with your "
            "CONSENSUS label (`PRODUCT CONSENSUS:` or `TECH CONSENSUS:`) and state the definitive revision. "
            "Otherwise continue the discussion with a concrete counter-proposal."
        )

    return await chat(model, system, [{"role": "user", "content": content}])


async def deliberate(
    task: str,
    plan: str,
    scenarios: str = "",
    research: str = "",
    on_round: callable = None,   # optional async callback(round, speaker, text) for display
) -> str:
    """
    Run back-and-forth rounds between Product Champion and Technical Perfectionist.
    Stops when both agents output their CONSENSUS label in the same round,
    or when MAX_ROUNDS is reached (last round forces convergence).
    Returns the full transcript string for the Manager to incorporate.
    """
    transcript_parts: list[str] = []
    force_final = False

    for r in range(1, MAX_ROUNDS + 1):
        prior = "\n\n".join(transcript_parts)

        product_text, tech_text = await asyncio.gather(
            _speak(_PRODUCT_SYSTEM, get_model("product_champion"), "product", task, plan, prior, scenarios, research, r, force_final),
            _speak(_TECH_SYSTEM,    get_model("detail_technician"),    "tech",    task, plan, prior, scenarios, research, r, force_final),
        )

        transcript_parts.append(f"### Round {r} — Product Champion\n{product_text}")
        transcript_parts.append(f"### Round {r} — Technical Perfectionist\n{tech_text}")

        if on_round:
            await on_round(r, "Product Champion", product_text)
            await on_round(r, "Technical Perfectionist", tech_text)

        # Natural convergence — both agents reached consensus this round
        if "PRODUCT CONSENSUS:" in product_text and "TECH CONSENSUS:" in tech_text:
            break

        # One round before cap: force final so agents know to converge next
        if r == MAX_ROUNDS - 1:
            force_final = True

    return "\n\n".join(transcript_parts)


async def review_phase(
    task: str,
    plan: str,
    phase: int,
    worker_results: list[dict],
    verification_report: list[dict],
    on_review: callable = None,
    veto_count: int = 0,
    prior_veto_feedback: str = "",
) -> tuple[str, str]:
    """
    One-pass chamber quality review of a completed phase.
    Both agents run in parallel. Each outputs [PHASE_OK] or [PHASE_ISSUES: ...].
    Returns (product_verdict, tech_verdict) — full text from each agent.

    veto_count: number of Gate 2 vetoes already recorded for this phase.
    prior_veto_feedback: structured feedback from the previous veto cycle.
    When veto_count >= 1, agents receive "confirm prior fixes" + "blocking-only" instructions.
    """
    # Build evidence summary
    results_text = "\n\n".join(
        f"### {r['role_id']} ({r.get('title', '')})\n{r.get('output', '')}"
        for r in worker_results
    )
    verify_text = "\n\n".join(
        f"### {v['file']}\nChecks: {' | '.join(v.get('checks', []))}\n"
        f"```\n{v.get('content', '')[:2000]}\n```"
        for v in verification_report
    ) if verification_report else "(no verification data)"

    content = (
        f"## Task\n{task}\n\n"
        f"## Plan — Phase {phase} milestone\n{plan}\n\n"
        f"## What was built\n{results_text}\n\n"
        f"## File verification\n{verify_text}\n\n"
        f"Review Phase {phase}'s output against the plan's milestone. "
        f"If all milestone deliverables are present, tests pass, and there are no obvious bugs: "
        f"output `[PHASE_OK]` followed by one sentence confirming. "
        f"If anything is missing, broken, or incomplete: "
        f"output `[PHASE_ISSUES: <specific problems>]` — be precise about what file or feature is wrong."
    )

    # Progressive prompting: inject confirm-prior-fixes and blocking-only context on veto 2+
    if veto_count >= 1 and prior_veto_feedback:
        content += (
            f"\n\n## Previous Veto Feedback (veto #{veto_count})\n{prior_veto_feedback}\n\n"
            "**IMPORTANT — Confirm prior fixes first.** Before raising any new issues, explicitly "
            "confirm whether each item from the previous veto has been resolved in the current "
            "artifacts. State each prior item and whether it is RESOLVED or STILL PRESENT.\n\n"
            "**Blocking-only mode.** Only flag issues that are strictly blocking — the milestone "
            "cannot be considered met without fixing them. Do not flag improvements, optimizations, "
            "style concerns, or non-blocking suggestions. If an issue is not blocking, do not veto."
        )
    messages = [{"role": "user", "content": content}]

    product_text, tech_text = await asyncio.gather(
        chat(get_model("product_champion"), _PRODUCT_SYSTEM, messages),
        chat(get_model("detail_technician"),    _TECH_SYSTEM,    messages),
    )

    if on_review:
        await on_review("Product Champion", product_text)
        await on_review("Technical Perfectionist", tech_text)

    return product_text, tech_text
