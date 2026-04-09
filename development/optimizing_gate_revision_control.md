# AI Firm — Gate 2 Reform: Bounded Chamber Veto

## Context and Grounding

Read these files before making any changes:
- `core/graph.py` — `phase_review_node` (around line 1332), `route_phase_review` (around line 1377), `advance_phase_node`, `gate_node` (around line 1231)
- `agents/assistant_managers.py` — the chamber agents (Product Champion + Tech Specialist)
- `agents/manager.py` — `replan()` function

**The problem in one sentence:** Gate 2 (`phase_review_node`) can veto indefinitely with no budget, its feedback does not flow into the Manager's revision input as a first-class field, and it re-evaluates from scratch each time rather than confirming prior fixes first.

**Do NOT change:** `gate_node`, `manager.review()`, the deliberation chamber (pre-mortem rounds), `agents/rejector.py`, any worker or verify node.

---

## Change 1 — New `FirmState` fields

Add to `FirmState` TypedDict in `core/graph.py`:

- `phase_review_veto_count: int` — counts Gate 2 vetoes on the current phase; reset to 0 in `advance_phase_node` alongside `revision_count` and `obstacle_retry_count`
- `chamber_veto_feedback: str` — the structured veto reasoning written by the chamber when they veto; empty string when no veto has occurred; replaced on each new veto; consumed by `manager_plan_revision_node`
- `chamber_prior_veto_feedback: str` — the veto feedback from the *previous* veto cycle; set at the start of each new `phase_review_node` call to whatever `chamber_veto_feedback` currently is; used to inject "confirm prior fixes" context into chamber prompts

Initialize all three with `0` / `""` / `""` in `initial_state`.

---

## Change 2 — Update `phase_review_node` in `core/graph.py`

### 2A — Carry forward prior veto feedback
At the very start of `phase_review_node`, before any chamber calls, copy `state["chamber_veto_feedback"]` into `state["chamber_prior_veto_feedback"]`. This preserves it for injection into the chamber prompts (Change 3), while `chamber_veto_feedback` is about to be overwritten.

### 2B — Write veto reasoning to `chamber_veto_feedback`
When the chamber returns a veto (currently the veto reasoning only goes to events), also write the combined chamber reasoning to `state["chamber_veto_feedback"]`. This field must contain: which agent vetoed, their specific objections, and whether each objection is described as blocking or non-blocking.

### 2C — Increment `phase_review_veto_count` on every veto
After writing `chamber_veto_feedback`, increment `state["phase_review_veto_count"]` by 1.

### 2D — Fix `gate_decision` transparency
When Gate 2 vetoes a phase that Gate 1 already passed (`gate_decision == "PHASE_COMPLETE"`), update `state["gate_decision"]` to `"PHASE_COMPLETE_VETOED"`. Append a clear event: `"Gate 2 override: chamber vetoed after Gate 1 PHASE_COMPLETE (veto #{n})"`. This makes the UI and history trend accurate.

---

## Change 3 — Progressive chamber prompts in `phase_review_node`

The chamber agents receive different prompt contexts depending on `phase_review_veto_count`.

### When `phase_review_veto_count == 0` (first review)
Standard behaviour — no changes to prompt. Full quality review; any genuine issue may trigger a veto.

### When `phase_review_veto_count >= 1` (all subsequent reviews)
Inject two additions into each chamber agent's prompt before they evaluate:

**Addition A — Confirm prior fixes first.**
Provide the contents of `state["chamber_prior_veto_feedback"]` and instruct each agent: *"Before raising any new issues, explicitly confirm whether each item from the previous veto has been resolved in the current artifacts. State each prior item and whether it is RESOLVED or STILL PRESENT."*

**Addition B — Blocking-only mode.**
Append the instruction: *"Only flag issues that are strictly blocking — the milestone cannot be considered met without fixing them. Do not flag improvements, optimizations, style concerns, or non-blocking suggestions. If an issue is not blocking, do not veto."*

These two additions apply to **both** chamber agents on every review after the first.

---

## Change 4 — Veto budget enforcement in `route_phase_review`

Replace the current routing logic in `route_phase_review` with the following decision tree:

**If both agents output `[PHASE_OK]`:** route to `cleanup` (unchanged).

**If one or both agents veto, and `phase_review_veto_count < 2`:** route to `recruiter_spawn` (existing behaviour — phase is redone with the revision delta).

**If one or both agents veto, and `phase_review_veto_count >= 2`:**
- Check whether the veto is **unanimous** (both agents vetoing) or **split** (only one agent vetoing).
- If **unanimous**: set `state["force_escalation"] = True`, append a `GATE2_DEADLOOP` event to the history trend, and route to `recruiter_spawn` — the super-manager will be invoked at the start of the next Manager revision call because `force_escalation` is True.
- If **split** (one agent approves, one vetoes): auto-approve. Append a warning to `task_memory.md` Phase History noting that Gate 2 split-vetoed at count N and was auto-approved. Route to `cleanup`.

The rationale for split auto-approve: the Manager already passed Gate 1; Gate 2's own agents disagree; one dissenter after two full veto cycles is noise, not a genuine blocking issue.

---

## Change 5 — Wire `chamber_veto_feedback` into Manager revision input

### In `manager_plan_revision_node` (`core/graph.py`)
The Manager currently receives `gate_feedback` (from Gate 1) when building a revision. Add `chamber_veto_feedback` as a second input. Pass it alongside `gate_feedback` to `manager.replan()`.

### In `agents/manager.py` `replan()`
Update `replan()` to accept an optional `chamber_feedback` parameter. When non-empty, append it to the revision context under a clearly labelled section: `## Gate 2 Chamber Objections`. The Manager's revision delta must address both Gate 1 and Gate 2 concerns explicitly. The `## REVISION DELTA — DO NOT SUMMARIZE` block should list items from both sources.

---

## Change 6 — Reset on phase advance

In `advance_phase_node`, add `phase_review_veto_count`, `chamber_veto_feedback`, and `chamber_prior_veto_feedback` to the list of fields reset to `0` / `""` / `""` alongside the existing resets for `revision_count` and `obstacle_retry_count`. Each phase starts with a clean Gate 2 slate.

---

## Integration Checklist

- [ ] `phase_review_veto_count` increments on each Gate 2 veto and resets on `advance_phase_node`
- [ ] `chamber_veto_feedback` is a non-empty string after any Gate 2 veto
- [ ] `chamber_prior_veto_feedback` holds the previous veto's content at the start of each new review
- [ ] Chamber agents receive "confirm prior fixes" context on veto 2+
- [ ] Chamber agents receive "blocking-only" instruction on veto 2+
- [ ] `gate_decision` shows `"PHASE_COMPLETE_VETOED"` in events when Gate 2 overrides Gate 1
- [ ] At `phase_review_veto_count >= 2` with unanimous veto: `force_escalation = True` is set
- [ ] At `phase_review_veto_count >= 2` with split veto: auto-approve fires and a warning is written to `task_memory.md` Phase History
- [ ] `manager.replan()` receives both `gate_feedback` and `chamber_veto_feedback`
- [ ] Revision delta visibly references Gate 2 objections when `chamber_veto_feedback` is non-empty
- [ ] All three new fields reset in `advance_phase_node`