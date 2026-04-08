# Firm Revision Proposal: Manager Drop & Summon Behavior

## 1. Phase-Based Model Assignment

### Planning Phase
- Run Chamber (Manager + Product Champion + Technical Perfectionist) on the **strongest available model** (122B or 70B).
- Chamber produces a **Briefing Package** at end of planning (see §2).
- Chamber also sets the **summon budget** for this task (how many times the strong model can be recalled).

### Execution Phase
- Manager **drops to moderate model** (e.g. Qwen3.5:35B) for all execution work.
- Manager prompt must include an explicit framing:
  > *"The planning phase was conducted at a higher capability level. Your role is faithful execution, not re-planning. If you encounter a situation not covered by the plan or a tripwire condition, do not improvise — escalate."*

---

## 2. Briefing Package (produced by strong model at end of planning)

```
{
  "plan": "...",
  "rationale": "Why these choices were made; what alternatives were rejected and why.",
  "tripwires": ["Conditions that would invalidate this plan and require escalation"],
  "open_questions": ["Unresolved issues the chamber could not settle"],
  "summon_budget": N
}
```

**The rationale is mandatory.** Without it, the execution manager will make locally reasonable decisions that violate the spirit of the plan.

---

## 3. Summon Types

### Type 1 — Reactive Summon (triggered by deadlock or exhausted revision budget)

Manager must produce an **Escalation Packet** before summoning:

```
{
  "relevant_plan_section": "...",
  "unmet_acceptance_criteria": ["..."],
  "last_N_worker_outputs": [...],
  "delta_log": "What changed (or didn't) across revision cycles",
  "manager_hypothesis": "Manager's own theory of why it is stuck"
}
```

- `manager_hypothesis` is **required and must be non-trivial** — the Rejector validates this before summon is permitted.
- Forcing the manager to articulate its theory often resolves the deadlock without summoning.

### Type 2 — Proactive Summon (triggered by tripwire or high uncertainty)

Two mechanisms:
- **Tripwire matching** — mechanical. Manager checks current situation against tripwires from Briefing Package. No judgment required.
- **Uncertainty flagging** — if a worker's self-evaluation flags high uncertainty AND the manager's own confidence in resolving it is low, this qualifies as a proactive summon trigger.

---

## 4. Summon Resolution

The strong model must return a **Resolution Artifact**, not just an answer:

```
{
  "decision": "...",
  "updated_rationale": "Did the original plan hold? What changed?",
  "updated_tripwires": ["Any new failure modes identified"],
  "handback": "Explicit instruction: Manager may now proceed with X."
}
```

The strong model's summon prompt must be scoped:
> *"You are being consulted on a specific issue. Do not re-evaluate the overall plan unless a tripwire condition is met."*

---

## 5. Summon Budget Enforcement

- Remaining budget is **visible to the execution manager at all times**.
- Budget exhaustion itself is a summon trigger (Type 1).
- Tasks that exhaust their budget are flagged for post-task review — they reveal systematic underestimation during planning.

---

## 6. Anti-Patterns to Prevent

| Anti-pattern | Prevention |
|---|---|
| **Summon inflation** — manager summons too readily | Require non-trivial `manager_hypothesis`; Rejector validates before summon is permitted |
| **Context bleed** — strong model re-evaluates entire plan during summon | Scope the summon prompt explicitly to the escalation packet only |
| **Plan drift** — execution manager improvises outside plan spirit | Rationale in Briefing Package + explicit "do not re-plan" framing in manager prompt |
| **Stale plan** — execution drifts but checkpoints catch it too late | Tripwires defined upfront; manager checks them actively, not just at milestones |
