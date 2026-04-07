Here's the clean instruction set:

---

## AI Firm — Speed Improvements: Coding Agent Instructions

### Overview
Two structural changes: (1) add a router layer as the first graph node, and (2) restructure the planning deliberation phase. Do not touch the execution graph (workers, verify, gate, phase loop).

---

### Change 1 — Router Node

**Goal:** Classify the incoming task into one of three tiers before any planning runs. Use the fastest available model. Exit early for simple tasks.

**Step 1 — Add `tier` to `FirmState`**

In `core/graph.py` (or wherever `FirmState` is defined), add:
```python
"tier": str  # "DIRECT" | "CONSULT" | "BUILD"
```

**Step 2 — Create `agents/router.py`**

- Model: `llama3.1:8b`
- Input: `task` (string) + `workspace_scan` (dict, same as Manager receives)
- Output: exactly one of `DIRECT`, `CONSULT`, `BUILD` — parse from the first line of the response
- Prompt (inline, not a file): give the model the three tier definitions and 6 hard-coded few-shot examples (2 per tier). Output must be a single word. Set max output tokens to 20.
- Few-shot examples to include:
  - DIRECT: "what is the definition of quantum mechanics", "what does async mean in Python"
  - CONSULT: "is adding a dark mode to the calculator a good idea", "how about a new UI for this project", "review my project structure"
  - BUILD: "build a calculator app", "add a login system", "implement the export feature"

**Step 3 — Create `agents/consult.py`**

- Model: `llama3:70b`
- Input: `task`, `workspace_scan`
- Runs a single Manager-style pass (reuse manager prompt in a stripped mode or write a short dedicated prompt)
- Output: a structured recommendation with sections: `## Assessment`, `## Suggestion`, `## Continue to full build? [Y/N prompt]`
- No Exploration, no Research, no chamber, no Rejector
- After printing output, prompt the user in the terminal: `"Continue to full BUILD pipeline? [y/N]: "`. If yes, re-enter the graph at `manager_plan` with `tier` set to `BUILD`. If no, exit.

**Step 4 — Add `router_node` to `core/graph.py`**

- Make it the first node in the graph, before `manager_plan`
- Add conditional edges from `router_node`:
  - `DIRECT` → call `llama3.1:8b` inline with a simple "answer this question concisely" prompt, print to terminal, end graph
  - `CONSULT` → `consult_node`
  - `BUILD` → `manager_plan` (existing flow, unchanged)

---

### Change 2 — Parallelize Exploration + Research

**Goal:** Run `exploration` and `research` concurrently instead of sequentially.

In `core/graph.py`, find where `exploration` and `research` are chained as sequential nodes. Replace with a single async fan-out step using `asyncio.gather(exploration_node(state), research_node(state))`. Both write to independent state fields (`exploration_report`, `research_report`) so there is no write conflict. After both complete, merge results back into state and proceed to deliberation. LangGraph supports this via a fan-out/fan-in pattern — use a parallel node or wrap in a single async node that calls both coroutines.

---

### Change 3 — Replace Chamber Deliberation with Pre-mortem Structure

**Goal:** Replace the open-ended dynamic round loop (up to 8 rounds) with a fixed 2-round structured pre-mortem. Total LLM calls go from up to 16 (8 rounds × 2 agents) to 5 (2 parallel + 2 parallel + 1 Manager synthesis).

**Step 1 — Rewrite `agents/assistant_managers.py`**

Replace the current round loop with this fixed sequence:

- **Pre-mortem Round 1** (run both in parallel via `asyncio.gather`):
  - Product Champion receives: task + plan + exploration_report + research_report
  - Prompt instruction: *"Assume this plan fails. From a product and user perspective, explain specifically why it will fail. Be concrete."*
  - Technical Perfectionist receives: same inputs
  - Prompt instruction: *"Assume this plan fails. From an implementation and technical perspective, explain specifically why it will fail. Be concrete."*

- **Pre-mortem Round 2** (run both in parallel via `asyncio.gather`):
  - Both agents receive: task + plan + the other agent's Round 1 pre-mortem
  - Prompt instruction: *"Given both failure modes identified, propose a concrete revision to the plan that addresses both. Output: `PRODUCT CONSENSUS: <your revision>` and `TECH CONSENSUS: <your revision>`."*

- **Manager synthesis** (single pass, reuse existing `manager.refine()`):
  - Receives both Round 2 outputs
  - Extracts `PRODUCT CONSENSUS:` and `TECH CONSENSUS:` labels (same as current parsing)
  - Produces the refined plan

**Step 2 — Remove the round counter / convergence check logic** that currently drives the dynamic loop. The pre-mortem is always exactly 2 rounds, no condition needed.

**Step 3 — Update deliberation state field**

`deliberation` in `FirmState` can remain as a string — just concatenate the pre-mortem outputs from both rounds into it for logging/blackboard purposes, same as before.

---

### Change 4 — Rejector Fast-Pass

**Goal:** Skip deep Rejector evaluation on the first attempt if the plan is structurally complete.

In `agents/rejector.py`, before sending to the model, run a quick Python-side structural check:

```python
REQUIRED_MARKERS = ["### Phases", "[milestone:", "### Success Criteria", "### Requirements"]

def structural_check(plan: str) -> bool:
    return all(marker in plan for marker in REQUIRED_MARKERS)
```

If `structural_check(plan)` returns `True` **and** `rejector_plan_count == 0`, emit `[APPROVED]` immediately without calling the LLM. Log this as `[STRUCTURAL_FAST_PASS]` in `rejector.log`. Only call the model when the structural check fails or on revision attempts (`rejector_plan_count >= 1`).

---

### What NOT to change
- The execution graph: workers, verify, gate, phase loop, phase_pivot, cleanup, advance_phase — leave untouched
- The Manager's planning prompt and plan format
- The Rejector's full evaluation logic (just add the fast-pass gate in front of it)
- The RAM budget and model selection logic
- The blackboard, logger, display, sandbox