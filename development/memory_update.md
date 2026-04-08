Here's a clean, self-contained instruction set covering both this conversation and the memory architecture discussion:

---

## AI Firm — Memory & Goal Stability: Coding Agent Instructions

### Overview
Two independent workstreams. Implement in order: (1) Memory system, then (2) Goal backbone. Do not touch the execution graph (workers, verify, gate, phase loop, phase_pivot, cleanup, advance_phase).

---

## Workstream 1 — Memory System

### Step 1 — Add four memory files to `.aifirm/`

Create these files on first run if they don't exist:
- `.aifirm/task_memory.md` — per-task working memory, resets each run
- `.aifirm/firm_memory.md` — append-only cross-run log
- `.aifirm/pattern_library.md` — indexed known patterns, append-only
- `.aifirm/success_board.md` and `.aifirm/failure_board.md` — structured outcome tables

### Step 2 — Add `constitution` and obstacle tracking to `FirmState`

```python
class FirmState(TypedDict):
    # ... existing fields unchanged ...
    constitution: str               # written once at task start, never modified
    obstacle_retry_count: int       # resets per phase, increments on worker failure
    last_obstacle_type: str         # "LOGIC" | "ENVIRONMENT" | "SCOPE"
```

### Step 3 — `manager_plan` node: write `task_memory.md` and read firm memory

At task start, Manager:
1. Reads last 10 entries of `firm_memory.md` and tag-filtered rows from `success_board.md` / `failure_board.md` matching the current task keywords
2. Reads relevant sections of `pattern_library.md`
3. Writes `task_memory.md` with this structure (and nothing else — do not reuse blackboard format):

```markdown
## Task Snapshot
Goal: {one-line goal}
Status: Phase {n} / {total} | Started: {timestamp}

## Key Decisions Made
(empty at start, Manager appends during run)

## Active Constraints
(extracted from plan)

## Unresolved Questions
(extracted from plan)
```

### Step 4 — `summarizer` node: harvest to firm memory at end of every run

After the existing summarizer logic, also:

1. **Append to `firm_memory.md`:**
```markdown
---
## [{date}] Task: {task_title}
Outcome: SUCCESS | PARTIAL | FAILURE ({phase count}, {rejector loop count})
Key learnings:
  - {bullet per significant decision or failure from task_memory.md}
Tags: #{tag1} #{tag2}
---
```

2. **Append high-signal items to `pattern_library.md`** under the appropriate section header (`## PATTERNS: Code Safety`, `## PATTERNS: UI`, `## PATTERNS: Planning`, etc.). Only write an entry if a Rejector rejection or Gate failure occurred — not on clean runs.

3. **Append one row to `success_board.md` or `failure_board.md`:**

```markdown
| {date} | {task} | {phase} | {what worked / failed} | {recovery if failure} | #{tags} |
```

Gate already scores phase outcomes — use its verdict to decide which board gets the row.

4. **Archive `task_memory.md`** to `.aifirm/archive/{YYYYMMDD}_{task_slug}.md` then reset it.

---

## Workstream 2 — Goal Backbone & Drift Prevention

### Step 5 — `manager_plan` node: write the Task Constitution

Immediately after generating the plan, Manager writes `.aifirm/task_constitution.md`. This file is **never modified after creation**. Structure:

```markdown
# TASK CONSTITUTION — {session_id}
_This document is read-only. No agent may modify it._

## Primary Objective
{one paragraph, concrete and specific}

## Definition of Done
- [ ] {criterion 1}
- [ ] {criterion 2}

## Hard Constraints
- {constraint 1}
- {constraint 2}

## What This Task Is NOT
- Not a {common drift pattern 1}
- Not a {common drift pattern 2}
- Environment/import errors are implementation obstacles, not new phases
```

The Manager prompt must explicitly instruct it to populate "What This Task Is NOT" based on task type (e.g. for any coding task, always include the environment obstacle line).

Inject the full constitution into the system prompt of: Manager (all subsequent calls), Rejector, and all Workers.

### Step 6 — Add `drift_detector` node

Insert between `gate_node` and whatever Manager node handles next-phase planning.

- Model: smallest available (8B), max 80 tokens output
- Inputs: Task Constitution + proposed next action/phase from Gate
- Prompt:

```
Constitution primary objective: {constitution.primary_objective}
Proposed next step: {proposed_next_action}

Does the proposed step directly advance the primary objective?
Answer only: ON_TRACK or DRIFTING
If DRIFTING, one sentence: what should the step be instead?
```

- If `ON_TRACK`: pass through to existing next node unchanged
- If `DRIFTING`: inject a one-line correction into Manager context and route to a `manager_refocus` call (single Manager pass, not a new planning cycle). The correction format:

```
[DRIFT CORRECTION] Primary objective is still: "{objective}". 
The current obstacle is an implementation problem. Resolve it within the current phase. Do not create a new phase.
```

### Step 7 — Gate node: classify failure type

When Gate records a phase failure, add a classification step before deciding next action:

```python
if phase_failed:
    if error_is_environment_related:   # import errors, missing modules, env setup
        state["last_obstacle_type"] = "ENVIRONMENT"
    elif error_is_scope_change:        # worker produced wrong output type/shape
        state["last_obstacle_type"] = "SCOPE"
    else:
        state["last_obstacle_type"] = "LOGIC"

    state["obstacle_retry_count"] += 1
```

Escalation rules:
- `obstacle_retry_count < 3`: retry within current phase (do not advance, do not create new phase)
- `obstacle_retry_count >= 3`: escalate, but route through `drift_detector` first to ensure the escalation is a *fix*, not a *reframe*
- Reset `obstacle_retry_count` to 0 on phase advance

---

## What NOT to change
- Execution graph: workers, verify, gate routing logic (except the addition in Step 7), phase loop, phase_pivot, cleanup, advance_phase
- Existing blackboard (keep it; `task_memory.md` is additive)
- Manager planning prompt structure and plan format
- Rejector full evaluation logic
- RAM budget and model selection
- Logger, display, sandbox