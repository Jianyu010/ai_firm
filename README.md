# AI Firm — Architecture Reference

A locally-hosted multi-agent orchestration system that plans, builds, reviews, and delivers software projects autonomously. Runs entirely via [Ollama](https://ollama.ai) — no cloud API keys required.

---

## Installation

### Prerequisites

- macOS (Apple Silicon recommended)
- [Ollama](https://ollama.ai) installed and running (`ollama serve`)
- Python 3.11+

### 1. Pull models

AI Firm works with any models you have installed in Ollama — no fixed set required. Use `ollama pull <model-name>` to add models; at startup the hardware survey detects what's installed and assigns roles automatically.

**Sample setup** (tuned for ~64 GB RAM):
```bash
ollama pull llama3.3:70b        # ~42 GB — planning, orchestration
ollama pull qwen2.5-coder:32b   # ~19 GB — coding, structured output
ollama pull llama3.1:8b         #  ~5 GB — routing, summarization
```

You need at least one model installed. Two or more is recommended so different roles land on different models. Larger models are preferred for planning; smaller ones handle routing and summarization. The startup dialog shows all detected models and lets you set context window sizes before launching.

### 2a. Run from source

```bash
git clone <repo>
cd AI_firm
pip install -r requirements.txt
python main.py
```

### 2b. Build the macOS app bundle

```bash
pip install pyinstaller PySide6 qasync
pyinstaller aifirm.spec
```

Output: `dist/AI Firm.app` — double-click to launch, no terminal needed.

> **After code changes:** re-run `pyinstaller aifirm.spec` to update the bundle. The `.app` is a frozen snapshot and does not pick up source changes automatically.

### Notes

- Ollama stays running as a background daemon after the app closes. Models remain loaded in VRAM (`keep_alive=-1`). Run `ollama stop <model>` to unload manually.
- Context window per model is capped in code (`core/ollama_client.py`): 70B models at 16K, 32B at 16K, 8B at 8K. This allows concurrent model loading.

---

## Quick Start

Launch `AI Firm.app` (or `python main.py`), enter a task and workspace directory in the startup dialog. You can adjust per-model context window sizes (num_ctx) here; all installed models are available to workers automatically — no manual enable/disable needed. All output files are written to the chosen workspace; internal state/logs go to `.aifirm/` inside it.

Once the window opens the firm runs as a **persistent conversation loop**. Type any follow-up message in the input bar at the bottom of the window and press Enter or click **Send**:

- **DIRECT** — General questions are answered in the Manager panel immediately. Type another message to continue chatting.
- **CONSULT** — Design/review questions get a structured recommendation in the Manager panel. Reply naturally (e.g. *"build it"*) to escalate to the full pipeline.
- **BUILD** — The full multi-agent pipeline runs. When it finishes, all panels clear and a large **TASK FINISHED** banner appears in the Summarizer (red on error). Type the next task to start again.

The input bar is disabled while the firm is processing and re-enabled automatically when it is waiting for your next message.

---

## System Architecture Overview

AI Firm orchestrates a team of specialized agents using [LangGraph](https://langchain-ai.github.io/langgraph/). A graph of nodes runs in sequence, with conditional routing at gate points. All LLM calls are async (Python `asyncio` + `ollama` Python client).

### Full Graph Flow

```
router
    │
    ├─ DIRECT ──→ answer shown in Manager panel (llama3.1:8b) → END
    │              (conversation loop awaits next input bar message)
    │
    ├─ CONSULT ──→ consult
    │                  │ recommendation shown in Manager panel → END
    │                  (user replies naturally; "build it" re-enters as BUILD)
    │
    └─ BUILD ──→ manager_plan    ← reads firm_memory (prior runs); writes constitution + task_memory
                    │
                    ↓ [initial plan only]
            explore_and_research     ← Scenario Explorer + Research run in parallel
                    │
                    ↓
              deliberation           ← Pre-mortem structured debate (until consensus, max 8 rounds)
                    │
                    ↓
             rejector_plan           ← Structural fast-pass check, then LLM review if needed
                    │ APPROVED
                    ├─────────────────────────────────────────────┐
                    │ MODIFY / REJECT                             │
                    ↓                                             │
          manager_plan_revision ──→ rejector_plan (loop)         │
                                                                  │
                              ┌───────────────────────────────────┘
                              ↓
                        recruiter_spawn      ← Staffs workers for current phase only
                              │
                              ↓
                           secretary         ← Sharpens role spec wording
                              │
                           workers           ← DAG-parallel tool-calling execution
                              │
                            verify           ← Syntax + execution checks on all written files
                              │
                             gate            ← Manager reviews milestone; classifies obstacles;
                              │                injects [DRIFT CORRECTION] at retry_count ≥ 3
             ┌────────────────┼────────────────┬──────────────────┐
         APPROVED         PHASE_COMPLETE    NEEDS_REVISION      FAILED
             │                 │            (cap: 15 revisions)    │
         phase_review     phase_review     manager_plan_revision  recruiter_spawn
             │ OK               │ OK                              (respawn phase)
           cleanup           cleanup
             │                 │
           readme         advance_phase     ← resets obstacle_retry_count
             │                 │
          summarize     drift_detector      ← checks next phase vs constitution (llama3.1:8b)
             │                 │
            END      [ON_TRACK] [DRIFTING]
                          │         │
                     phase_pivot  manager_refocus → recruiter_spawn
                          │
                    [PROCEED] [ADAPT]
                         │       │
                   recruiter  manager_plan_revision

          summarize (end of run)
              └── appends firm_memory.md, pattern_library.md, boards
              └── archives task_memory.md → .aifirm/archive/
```

**Key routing rules:**
- `explore_and_research` only runs on the *initial* plan. Revisions skip straight to `rejector_plan`.
- `gate → advance_phase` only fires when the Manager declares `[PHASE_COMPLETE]` (milestone met, more phases remain).
- `revision_count` caps at 15 per phase; at cap → force `summarize`.
- `rejector_plan_count` drives pressure escalation: after 2+ challenges, Rejector's threshold lowers.
- `advance_phase` resets `revision_count` and `obstacle_retry_count` to 0 so each phase gets a fresh budget.
- `drift_detector` runs on every phase transition; on `DRIFTING` routes to `manager_refocus` (single-pass correction) instead of `phase_pivot`.

---

## State Architecture

All nodes read from and write to a shared `FirmState` TypedDict (LangGraph):

| Field | Type | Description |
|---|---|---|
| `task` | `str` | User's original request |
| `workspace` | `str` | Absolute path where workers write files |
| `workspace_scan` | `dict` | Existing file list + README excerpt (for Manager's initial assessment) |
| `tier` | `str` | `DIRECT` / `CONSULT` / `BUILD` — set by Router |
| `plan` | `str` | Manager's structured plan (all phases) |
| `roles` | `list[dict]` | Role specs spawned by Recruiter for current phase |
| `worker_results` | `Annotated[list, add]` | All worker outputs across all phases (cumulative) |
| `verification_report` | `list[dict]` | File contents + syntax/run checks (replaced each phase) |
| `deliberation` | `str` | Full transcript from the assistant managers' chamber |
| `exploration_report` | `str` | 3 alternative designs from Scenario Explorer |
| `research_report` | `str` | Competitor research from Product Champion |
| `allowed_models` | `list[dict]` | All installed tool-capable models, annotated with `concurrent` flag |
| `current_phase` | `int` | 1-indexed phase currently executing |
| `phase_worker_results` | `list[dict]` | Worker results for current phase only (replaced each phase) |
| `gate_raw` | `str` | Manager's unprocessed gate response |
| `gate_decision` | `str` | Parsed decision: `APPROVED` / `PHASE_COMPLETE` / `NEEDS_REVISION` / `FAILED` |
| `gate_feedback` | `str` | Manager's detailed reasoning (used for replanning) |
| `revision_count` | `int` | Revision attempts on current phase (resets per phase) |
| `rejector_plan_count` | `int` | Plan challenge counter (drives pressure escalation) |
| `events` | `Annotated[list, add]` | Running event log (cumulative) |
| `constitution` | `str` | Immutable task contract written once at planning time |
| `obstacle_retry_count` | `int` | Consecutive gate failures on current phase (resets per phase) |
| `last_obstacle_type` | `str` | `ENVIRONMENT` / `SCOPE` / `LOGIC` — last gate failure classification |

---

## Agents

### Router
**File:** `agents/router.py`
**Model:** dynamically assigned (smallest available tier)

First node in every run. Classifies the task into one of three tiers using 6 few-shot examples and max 20 output tokens.

| Tier | Meaning | Next node |
|---|---|---|
| `DIRECT` | Knowledge question, definition, explanation — no project work | Answer inline, then END |
| `CONSULT` | Design advice, project review, "should I" question | `consult_node` |
| `BUILD` | Create or modify files, implement a feature | `manager_plan` |

Defaults to `BUILD` if the response is unparseable.

---

### Consult
**File:** `agents/consult.py`
**Model:** dynamically assigned (tier-2/3 model)

Single-pass assessment for `CONSULT` tasks. Produces a structured recommendation displayed in the Manager panel:

```
## Assessment
## Suggestion
## Continue to full build?
```

After the recommendation appears the graph ends and the conversation loop re-enables the input bar. The user can ask a follow-up question (stays in CONSULT/DIRECT flow) or say something like *"go ahead and build it"* which the Router will classify as BUILD and route to the full pipeline.

---

### Manager
**File:** `agents/manager.py`
**Model:** `llama3.3:70b`
**Prompt:** `prompts/manager.md`

The central orchestrator. Writes plans, refines them after deliberation, reviews phase outputs, and writes the final README.

**Functions:**
- `plan(task, workspace_scan, firm_context)` — Initial plan. Receives last 10 `firm_memory.md` entries as `firm_context`. Declares `Mode: SCRATCH` or `Mode: INCREMENTAL`, writes `### Requirements` section, splits work into `### Phases` with testable `[milestone: ...]` markers and `### Success Criteria`. After this call, `manager_plan_node` writes `task_constitution.md` and `task_memory.md`.
- `refine(task, plan, deliberation, exploration_report)` — Incorporates `PRODUCT CONSENSUS:` and `TECH CONSENSUS:` from chamber transcript into the plan.
- `replan(task, revision_feedback)` — Produces a revised plan addressing gate feedback or Rejector concerns. Also called by `manager_refocus_node` for single-pass drift correction.
- `review(plan, worker_results, verification_report, current_phase)` — Gate review. Sees actual file contents + syntax/execution checks. Outputs one of: `[PHASE_COMPLETE]`, `[APPROVED]`, `[NEEDS_REVISION]`, `[FAILED]`.
- `write_readme(task, plan, all_worker_results)` — Generates a user-facing `README.md` after final approval.

All Manager calls have the Task Constitution prepended to the system prompt via `_with_constitution()`.

**Plan format:**
```
## Plan: <short name>
### Requirements
- <inferred requirement>
### Goal
<one sentence>
### Phases
#### Phase 1: <name> [milestone: <testable condition>]
- <subtask> — needs: coder | analyst | visual
### Success Criteria
- <overall done condition>
### Notes
<tech stack, edge cases, constraints>
```

---

### Scenario Explorer + Research (parallel)
**Files:** `agents/scenario_explorer.py`, `agents/researcher.py`
**Node:** `explore_and_research_node` (single parallel node in graph)

Both run concurrently via `asyncio.gather()` before deliberation opens.

- **Scenario Explorer** (`llama3.3:70b`, prompt: `scenario_explorer.md`) — Generates 3 alternative design approaches (A/B/C) as seeds for the chamber.
- **Product Champion Research** (`llama3.3:70b`) — Fetches competitor and similar-product pages (up to 10 URL fetches) and returns a research report injected into every chamber round.

Running both in parallel saves the sequential cost of waiting for exploration before research can start.

---

### Deliberation Chamber (Product Champion + Technical Perfectionist)
**File:** `agents/assistant_managers.py`
**Prompts:** `prompts/product_champion.md`, `prompts/tech_perfectionist.md`

Two assistant managers debate the Manager's plan using a **pre-mortem structure**. Both agents run in parallel each round via `asyncio.gather()`. Runs until both output their consensus label in the same round, or up to 8 rounds (round 7 sets `force_final` to guarantee convergence).

| Agent | Model | Focus |
|---|---|---|
| Product Champion | `llama3.3:70b` | UX, completeness, user delight, distribution |
| Technical Perfectionist | `qwen2.5-coder:32b` | Edge cases, platform compatibility, error handling, correctness |

**Round structure:**
- **Round 1** — Pre-mortem: each agent assumes the plan fails and explains *specifically* why from their perspective (product vs. technical). Forces concrete failure-mode identification rather than vague critique.
- **Rounds 2+** — Each agent proposes a concrete revision addressing the failure modes. When ready to converge, outputs `PRODUCT CONSENSUS: <revision>` / `TECH CONSENSUS: <revision>`.
- **Convergence** — Chamber closes when both labels appear in the same round.
- The Manager receives the full transcript and uses it to refine the plan.

---

### Rejector
**File:** `agents/rejector.py`
**Model:** `qwen2.5-coder:32b`
**Prompt:** `prompts/rejector.md`

Reviews the Manager's plan before any workers are spawned.

**Structural fast-pass:** Before calling the LLM, checks for required plan markers:
```python
["### Phases", "[milestone:", "### Success Criteria", "### Requirements"]
```
If all markers are present **and** this is the first review attempt (`challenge_count == 0`), the plan is approved immediately without an LLM call. Logged as `[STRUCTURAL_FAST_PASS]` in `rejector.log`.

**LLM checks (when fast-pass doesn't apply):**
1. Does the plan have a `### Requirements` section? → If not: `[REJECT]`
2. Are requirements appropriate for the deliverable type? → Missing items: `[REJECT]`
3. Are success criteria specific and verifiable? → Vague criteria: `[MODIFY]`
4. Is scope appropriate? → Over-/under-engineered: `[MODIFY]` or `[REJECT]`

**Pressure escalation:** After 2 rejections, a "critical flaws only" note is appended. After 4+, Rejector is told to approve unless output would be completely broken.

**Output:** `(decision, feedback)` where decision is `"APPROVED"`, `"MODIFY"`, or `"REJECT"`.

The Task Constitution is prepended to the Rejector's system prompt on every call so it reviews plans against the original objective, not an evolved interpretation of it.

---

### Recruiter
**File:** `agents/recruiter.py`
**Model:** `llama3.3:70b`
**Prompt:** `prompts/recruiter.md`

Reads the plan and produces a JSON array of role specs for the **current phase only**.

**Role spec schema:**
```json
{
  "role_id": "snake_case_id",
  "title": "Human Readable Title",
  "backstory": "You are a [specific expertise]. [2–3 personality sentences.]",
  "model": "qwen2.5-coder:32b",
  "task": "Precise description of what to produce for this specific project.",
  "output_format": "Exact deliverable spec — which files to write, what format.",
  "receives_from": null
}
```

**Model selection:** The Recruiter receives all installed models split into two groups:
- **Concurrent** — fit alongside the Manager in RAM; no swap delay; preferred for parallel workers.
- **On-demand** — larger models that may briefly swap out the Manager; used when their strengths clearly justify it.

The Recruiter chooses freely from both groups based on task fit. A final guard in `recruiter_spawn_node` overrides any non-tool-capable (e.g. vision-only) or hallucinated model name to the `detail_technician` fallback.

**Role count discipline:** 1–2 roles for simple tasks, 3 for multi-file projects, 4 only for explicitly multi-component tasks.

---

### Worker
**File:** `agents/worker.py`
**Model:** Per role spec

Workers execute their task via a **tool-calling agent loop**.

**Available tools:**

| Tool | Purpose |
|---|---|
| `write_file(path, content)` | Create or overwrite a file in the workspace |
| `read_file(path)` | Read an existing workspace file |
| `list_files()` | List all non-`.aifirm` files in workspace |
| `run_python(code, timeout=30)` | Execute a Python snippet in workspace directory |
| `shell(command, timeout=30)` | Run any shell command in workspace directory |
| `fetch_url(url, max_chars=8000)` | HTTP GET and return response text |

**Tool-calling loop:** Send → model responds with tool calls → execute → append result → repeat until final text response. Max 20 iterations. Handles both structured `tool_calls` (native Ollama) and JSON-in-content fallback (`qwen2.5-coder:32b`).

The Task Constitution is prepended to every worker's system prompt so workers know the overall objective, hard constraints, and scope boundaries while executing their subtask.

---

### Secretary
**File:** `agents/secretary.py`
**Model:** `qwen2.5-coder:32b`
**Prompt:** `prompts/secretary.md`

Runs between `recruiter_spawn` and `workers`. Sharpens role spec wording — no veto, no restructuring, single pass. Non-blocking (falls back to original roles on parse failure).

---

### Verify Node
**File:** `core/graph.py` (`verify_node`)

Runs automatically after workers complete, before gate review. For each `.py` file: `ast.parse()` syntax check + run with 5s timeout. Passes real file contents and check results to `manager.review()`.

---

### Drift Detector
**File:** `core/graph.py` (`drift_detector_node`)
**Model:** `llama3.1:8b`

Runs after every `advance_phase`, before `phase_pivot`. Checks whether the proposed next phase directly advances the task's primary objective as stated in the Task Constitution.

- **Input:** Constitution primary objective + plan context for the upcoming phase
- **Output:** `ON_TRACK` → continues to `phase_pivot` unchanged; `DRIFTING` → routes to `manager_refocus` with a one-sentence correction
- Uses max ~80 tokens; intentionally lightweight (8B model, constrained prompt)

---

### Manager Refocus
**File:** `core/graph.py` (`manager_refocus_node`)
**Model:** `llama3.3:70b`

Single targeted Manager correction triggered when `drift_detector` returns `DRIFTING`. Not a full replanning cycle — injects the drift correction into `gate_feedback` and calls `manager.replan()` once. Routes directly to `recruiter_spawn` to resume execution without re-entering the deliberation chamber.

---

### Phase Pivot Node
**File:** `core/graph.py` (`phase_pivot_node`)
**Model:** `llama3.3:70b`

Runs after `drift_detector` confirms `ON_TRACK`. Asks whether what Phase N actually built changes the approach for Phase N+1. Outputs `[PROCEED]` or `[ADAPT: reason]`. 1 LLM call per phase transition.

---

### Summarizer
**File:** `agents/summarizer.py`
**Model:** `llama3.1:8b`
**Prompt:** `prompts/summarizer.md`

Maintains the **Blackboard** (`.aifirm/blackboard.md`). Updated when accumulated events exceed `COMPRESS_THRESHOLD` (20). Also condenses verbose plans for display via `condense_plan()`.

At end of run, harvests to persistent firm memory:
1. Appends a structured entry to `firm_memory.md` (outcome, phase count, rejector loops, key learnings, tags)
2. Appends to `pattern_library.md` only when a rejection or gate failure occurred (not on clean runs)
3. Appends one row to `success_board.md` or `failure_board.md` based on gate verdict
4. Archives `task_memory.md` to `.aifirm/archive/<date>_<slug>.md` and resets it

---

## Core Infrastructure

### Ollama Client (`core/ollama_client.py`)
- Connects to `http://127.0.0.1:11434`
- `chat(model, system, messages)` — single-turn, no tools
- `chat_with_tools(model, system, messages, tools, tool_executor, ...)` — full agent loop
- Both functions pass `num_ctx` per model to cap KV-cache allocation and allow concurrent loading. Known defaults (overridable in the startup dialog):

| Model | `num_ctx` |
|---|---|
| `Qwen3.5:122b` | 32 768 |
| `llama3.3:70b` | 16 384 |
| `llama3:70b` | 16 384 |
| `qwen2.5-coder:32b` | 16 384 |
| `llama3.1:8b` | 8 192 |
| `llama3.2-vision:latest` | 8 192 |
| `moondream:latest` | 4 096 |

Unknown models default to 8 192.

- `_parse_text_tool_calls(content)` — fallback parser for JSON-in-content tool calls
- `load_prompt(name)` — loads `prompts/{name}.md`
- `keep_alive=-1` — models stay in VRAM indefinitely until manually stopped

### Firm Memory (`core/firm_memory.py`)

Persistent memory across runs. Initialised at startup via `firm_memory.init(workspace)`, which creates the following files under `.aifirm/` if they don't exist:

| File | Purpose |
|---|---|
| `task_memory.md` | Per-run working memory: goal snapshot, key decisions, constraints, questions. Written at plan time; archived at run end. |
| `firm_memory.md` | Append-only cross-run log. Each entry records outcome, phase count, rejector loops, learnings, and tags. |
| `pattern_library.md` | Indexed known patterns under section headers (`## PATTERNS: Planning`, `## PATTERNS: Code Safety`, `## PATTERNS: UI`). Written only on failure or rejection. |
| `success_board.md` | Table of successful runs: date, task, phase, what worked, tags. |
| `failure_board.md` | Table of failed runs: date, task, phase, what failed, recovery action, tags. |
| `task_constitution.md` | Immutable task contract (see below). |
| `archive/<date>_<slug>.md` | Archived `task_memory.md` from each completed run. |

**Task Constitution** — written once by `manager_plan_node` at the start of each run, never modified afterward. Contains:
- **Primary Objective** — one paragraph, concrete and specific
- **Definition of Done** — verifiable checklist
- **Hard Constraints** — rules about phase creation and tech stack
- **What This Task Is NOT** — explicit drift guardrails (e.g. coding tasks always include "environment errors are implementation obstacles, not new phases")

The constitution is injected into the system prompts of Manager (all calls), Rejector, and all Workers via `firm_memory.get_constitution()`.

**Prior-run context injection** — on initial planning (`revision_count == 0`), Manager receives the last 10 entries from `firm_memory.md` and tag-filtered rows from the boards as additional context before generating the plan.

---

### Blackboard (`core/blackboard.py`)
Shared state document at `.aifirm/blackboard.md`. Read by Manager during planning and replanning. Written by Summarizer. Distinct from `task_memory.md` — the blackboard is the Summarizer's compressed view of current agent state, while task memory is a structured goal+decision log.

### Workspace Safety (`core/workspace.py`)
- `check_safety(cwd)` — blocks system directories, home directory, Desktop root, paths < 3 components deep
- `scan(cwd)` — lists up to 60 files (ignoring `.aifirm`, `.git`, `__pycache__`, `node_modules`, `.venv`) and reads first 800 chars of README if present

### Logger (`core/logger.py`)
All artifacts written to `<workspace>/.aifirm/logs/`:
- `recruitment.log` — hire/fire/complete events
- `agents/{role_id}_{timestamp}/` — per-agent profile + conversation
- `rejector.log` — all Rejector decisions (including `[STRUCTURAL_FAST_PASS]`)
- `blackboard_snapshots/` — timestamped blackboard states

### Display (`core/gui.py` / `core/display.py`)
`core/gui.py` is the primary display — a PySide6 window driven by the `FirmDisplay` singleton (`ui`). `core/display.py` is the legacy terminal fallback (Rich-based TUI); it exposes an identical public API.

`FirmDisplay` owns an `asyncio.Queue` that the input bar writes to. `await ui.get_user_input()` suspends the conversation loop until the user presses Enter, enabling the chatbot-style interaction between runs. `ui.show_task_complete(message, is_error)` clears all live panels and renders a large banner in the Summarizer box at the end of a BUILD run.

---

## Worker Execution: DAG Parallelism

Workers are sorted topologically by `receives_from` into levels. Within each level, different-model roles run in parallel via `asyncio.gather()`; same-model roles serialize through Ollama's queue.

---

## Models in Use

### Firm infrastructure (always used)

Infrastructure roles are assigned dynamically at startup based on parameter size tiers — no specific model names are required.

| Tier | Roles | Examples |
|---|---|---|
| Largest (T1/T2, 50B+) | Manager, Recruiter, Product Champion, Scenario Explorer | `llama3.3:70b` (~42 GB) |
| Mid (T3/T4, 10–50B) | Secretary, Rejector, Technical Perfectionist, Summarizer | `qwen2.5-coder:32b` (~19 GB) |
| Smallest (T5, <10B) | Router | `llama3.1:8b` (~5 GB) |

### Worker models

Any installed, tool-capable model is eligible for worker assignment. At startup the hardware survey measures every Ollama model's actual RAM footprint and marks it as **concurrent** (fits alongside the Manager without swapping) or **on-demand** (requires a brief swap). The Recruiter receives this full annotated list and picks the best fit per role — no pre-selection required.

Vision-only models (`llava`, `moondream`, etc.) are excluded from worker assignment automatically.

All models must be pulled via `ollama pull <model>` before use.

---

## File Structure

```
AI_firm/
├── main.py                    Entry point; Qt/qasync event loop, startup dialog, conversation loop
├── aifirm.spec                PyInstaller build spec (produces dist/AI Firm.app)
├── agents/
│   ├── router.py              Task classifier (DIRECT / CONSULT / BUILD)
│   ├── consult.py             Single-pass assessment for CONSULT-tier tasks
│   ├── manager.py             Plan, refine, review, write_readme
│   ├── assistant_managers.py  Chamber: pre-mortem deliberation + phase review
│   ├── scenario_explorer.py   Generate 3 alternative design seeds
│   ├── researcher.py          Competitor research (fetch_url loop)
│   ├── recruiter.py           Spawn role specs for current phase
│   ├── secretary.py           Sharpen role spec wording (post-recruiter, pre-worker)
│   ├── worker.py              Tool-calling agent loop + 6 tools
│   ├── rejector.py            Plan validation with structural fast-pass
│   └── summarizer.py          Blackboard maintenance + plan condensing
├── core/
│   ├── graph.py               LangGraph state machine (all nodes + edges)
│   ├── ollama_client.py       Async Ollama wrapper + per-model num_ctx limits
│   ├── models.py              Model catalog + RAM budget computation
│   ├── blackboard.py          Shared state document I/O (per-run)
│   ├── firm_memory.py         Persistent cross-run memory (constitution, boards, logs)
│   ├── sandbox.py             Python code extraction + workspace exec (legacy)
│   ├── workspace.py           Safety check + file scan
│   ├── logger.py              Disk logging of all artefacts
│   ├── display.py             Rich TUI (live panels) — GUI mode
│   ├── display_terminal.py    Terminal fallback display
│   └── gui.py                 PySide6 window, startup dialog, input bar, stylesheet
└── prompts/
    ├── manager.md
    ├── scenario_explorer.md
    ├── product_champion.md
    ├── tech_perfectionist.md
    ├── recruiter.md
    ├── secretary.md
    ├── rejector.md
    ├── summarizer.md
    └── phase_pivot.md
```

---

## Key Design Patterns

1. **Persistent conversation loop** — `run_firm` never exits until the window closes. After each graph run (DIRECT answer, CONSULT recommendation, or BUILD completion) the loop calls `await ui.get_user_input()`, re-enables the input bar, and waits for the next message. The firm acts as a chatbot for questions and as a builder for implementation tasks — in the same session.

2. **Router first** — Every message is classified into DIRECT / CONSULT / BUILD before any planning. Direct questions are answered in one fast call (shown full in the Manager panel); consult questions get a single-pass assessment; only BUILD enters the full pipeline. The Router runs on every message in the conversation loop, so the tier can change between turns.

3. **BUILD completion banner** — When a BUILD pipeline finishes (or errors), all panels are cleared and a large coloured banner appears in the Summarizer box: green "TASK FINISHED · Gate: …" on success, red "ERROR: …" on exception. After the banner the input bar is re-enabled for the next task.

4. **Pre-mortem deliberation** — Round 1 forces both chamber agents to identify concrete failure modes before proposing solutions. Subsequent rounds converge on revisions. Same convergence loop as before (max 8 rounds, `force_final` on round 7).

5. **Parallel exploration + research** — Scenario Explorer and competitor research run concurrently (`asyncio.gather`), cutting the pre-deliberation wait roughly in half.

6. **Rejector structural fast-pass** — Structurally complete plans (all 4 required markers present) are approved without an LLM call on the first attempt. LLM evaluation only runs when structure is incomplete or on revision attempts.

7. **Bounded context windows** — `num_ctx` is set per model on every API call. Keeps VRAM predictable and allows multiple models to be loaded concurrently.

8. **Tool-calling worker loop** — Workers iterate requesting tools (write_file, run_python, etc.) until they produce a final response. No post-hoc sandbox extraction.

9. **Phase-gated execution** — Multi-step projects run one phase at a time. Gate reviews real file contents before advancing.

10. **Verification before gate** — `verify_node` always runs between workers and gate. Manager sees syntax errors and runtime results, not just worker summaries.

11. **Model diversity in chamber** — Product Champion (`llama3.3:70b`) and Technical Perfectionist (`qwen2.5-coder:32b`) have different training → different blind spots → more genuine disagreement.

12. **Secretary sharpening** — After Recruiter spawns roles, Secretary rewrites vague task/output_format fields to be project-specific and file-explicit.

13. **Dynamic model selection** — All installed tool-capable models are available to the Recruiter. The hardware survey annotates each as *concurrent* (fits alongside Manager in RAM) or *on-demand* (requires a brief swap). The Recruiter chooses freely from both groups based on task fit; concurrent models are preferred for parallel workers to avoid swap delays.

14. **Chamber quality gate** — Before any phase advances or final approval, both chamber agents review actual artifacts. Only when both say `[PHASE_OK]` does the project move forward.

15. **Workspace cleanup** — After each phase passes chamber review, `__pycache__`, `*.pyc`, `.DS_Store`, and stale revision files are removed automatically.

16. **Phase pivot** — After each phase completes, a reflection step checks whether what was built suggests a better approach for the next phase.

17. **Pressure escalation** — Rejector's acceptance threshold lowers after repeated challenges to prevent infinite replanning loops.

18. **Topological DAG parallelism** — Workers execute in dependency order; same-model roles serialize through Ollama's queue, different-model roles run in parallel.

19. **Task Constitution** — An immutable contract written once at plan time and injected into Manager, Rejector, and Worker system prompts on every call. Anchors all agents to the original objective throughout a multi-phase run.

20. **Obstacle classification** — Gate failures are classified as `ENVIRONMENT` (import/dependency errors), `SCOPE` (wrong output shape), or `LOGIC` (incorrect implementation). At `obstacle_retry_count >= 3`, a `[DRIFT CORRECTION]` is automatically injected into the replanning feedback to prevent the Manager from reframing an implementation obstacle as a new phase.

21. **Drift detection on phase advance** — After every `advance_phase`, a lightweight 8B check compares the proposed next step against the constitution's primary objective. `DRIFTING` triggers `manager_refocus` (one targeted correction pass) rather than a full replanning cycle.

22. **Cross-run learning** — `firm_memory.md` is an append-only log. Each completed run contributes outcome data, learnings, and outcome board rows that inform the Manager's initial plan on subsequent runs. Pattern entries are only written when failures or rejections occur — clean runs leave the pattern library unchanged.
