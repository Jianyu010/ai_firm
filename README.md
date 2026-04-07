# AI Firm — Architecture Reference

A locally-hosted multi-agent orchestration system that plans, builds, reviews, and delivers software projects autonomously. Runs entirely via [Ollama](https://ollama.ai) — no cloud API keys required.

---

## Quick Start

```bash
cd /path/to/your/project          # NOT your home or Desktop root
aifirm "build a simple calculator app"
```

The `aifirm` binary is at `~/.local/bin/aifirm` (ensure this is in your `PATH`). All output files are written to the current directory; internal state/logs go to `.aifirm/`.

---

## System Architecture Overview

AI Firm orchestrates a team of specialized agents using [LangGraph](https://langchain-ai.github.io/langgraph/). A graph of nodes runs in sequence, with conditional routing at gate points. All LLM calls are async (Python `asyncio` + `ollama` Python client).

### Full Graph Flow

```
manager_plan
    │
    ↓ [initial plan only]
exploration          ← Scenario Explorer seeds 3 alternative designs
    │
    ↓
research             ← Product Champion researches competitors online (fetch_url, up to 5 fetches)
    │
    ↓
deliberation         ← Product Champion + Technical Perfectionist debate (dynamic rounds)
    │
    ↓
rejector_plan        ← Rejector validates the plan before any workers spawn
    │ APPROVED
    ├─────────────────────────────────────────────┐
    │ MODIFY / REJECT                             │
    ↓                                             │
manager_plan_revision ──→ rejector_plan (loop)   │
                                                  │
                          ┌───────────────────────┘
                          ↓
                    recruiter_spawn      ← Staffs workers for current phase only
                          │
                          ↓
                       secretary         ← Sharpens role spec wording (single pass, no veto)
                          │
                          (workers → verify → gate as before)
                          │
                     phase_review        ← Chamber checks artifacts: [PHASE_OK] or [PHASE_ISSUES]
                          │ OK
                          ↓
                        cleanup          ← Removes __pycache__, *.pyc, stale revision files
                          │
                          ↓
                       workers           ← DAG-parallel execution via tool-calling loop
                          │
                          ↓
                        verify           ← Syntax + execution checks on all written files
                          │
                          ↓
                         gate            ← Manager reviews phase milestone with real file contents
                          │
         ┌────────────────┼────────────────┬──────────────────┐
     APPROVED         PHASE_COMPLETE    NEEDS_REVISION      FAILED
         │                 │            (cap: 15 revisions)    │
     phase_review     phase_review     manager_plan_revision  recruiter_spawn
         │                 │                                   (respawn phase)
         ↓ [OK]            ↓ [OK]
       cleanup          cleanup
         │                 │
       readme         advance_phase
                           │
                       phase_pivot      ← Checks if Phase N+1 should adapt based on Phase N evidence
      summarize            │
         │          [PROCEED] [ADAPT]
        END               │       │
                    recruiter  manager_plan_revision
```

**Key routing rules:**
- Deliberation only runs on the *initial* plan. Revisions skip straight to `rejector_plan`.
- `gate → advance_phase` only fires when the Manager declares `[PHASE_COMPLETE]` (milestone met, more phases remain).
- `revision_count` caps at 3 per phase; at cap → force `summarize`.
- `rejector_plan_count` drives pressure escalation: after 2+ challenges, Rejector's threshold lowers.
- `advance_phase` resets `revision_count` to 0 so each phase gets a fresh budget.

---

## State Architecture

All nodes read from and write to a shared `FirmState` TypedDict (LangGraph):

| Field | Type | Description |
|---|---|---|
| `task` | `str` | User's original request |
| `workspace` | `str` | Absolute path where workers write files |
| `workspace_scan` | `dict` | Existing file list + README excerpt (for Manager's initial assessment) |
| `plan` | `str` | Manager's structured plan (all phases) |
| `roles` | `list[dict]` | Role specs spawned by Recruiter for current phase |
| `worker_results` | `Annotated[list, add]` | All worker outputs across all phases (cumulative) |
| `verification_report` | `list[dict]` | File contents + syntax/run checks (replaced each phase) |
| `deliberation` | `str` | Full transcript from the assistant managers' chamber |
| `exploration_report` | `str` | 3 alternative designs from Scenario Explorer |
| `current_phase` | `int` | 1-indexed phase currently executing |
| `phase_worker_results` | `list[dict]` | Worker results for current phase only (replaced each phase) |
| `gate_raw` | `str` | Manager's unprocessed gate response |
| `gate_decision` | `str` | Parsed decision: `APPROVED` / `PHASE_COMPLETE` / `NEEDS_REVISION` / `FAILED` |
| `gate_feedback` | `str` | Manager's detailed reasoning (used for replanning) |
| `revision_count` | `int` | Revision attempts on current phase (resets per phase) |
| `rejector_plan_count` | `int` | Plan challenge counter (drives pressure escalation) |
| `events` | `Annotated[list, add]` | Running event log (cumulative) |

---

## Agents

### Manager
**File:** `agents/manager.py`  
**Model:** `llama3:70b`  
**Prompt:** `prompts/manager.md`

The central orchestrator. Writes plans, refines them after deliberation, reviews phase outputs, and writes the final README.

**Functions:**
- `plan(task, workspace_scan)` — Initial plan. Declares `Mode: SCRATCH` or `Mode: INCREMENTAL`, writes `### Requirements` section, splits work into `### Phases` with testable `[milestone: ...]` markers and `### Success Criteria`.
- `refine(task, plan, deliberation, exploration_report)` — Incorporates `PRODUCT CONSENSUS:` and `TECH CONSENSUS:` from chamber transcript into the plan. Updates Requirements and Success Criteria.
- `replan(task, revision_feedback)` — Produces a revised plan addressing gate feedback or Rejector concerns.
- `review(plan, worker_results, verification_report, current_phase)` — Gate review. Sees actual file contents + syntax/execution checks. Outputs one of: `[PHASE_COMPLETE]`, `[APPROVED]`, `[NEEDS_REVISION]`, `[FAILED]`.
- `write_readme(task, plan, all_worker_results)` — Generates a user-facing `README.md` after final approval.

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

### Scenario Explorer
**File:** `agents/scenario_explorer.py`  
**Model:** `llama3:70b`  
**Prompt:** `prompts/scenario_explorer.md`

Runs once before deliberation. Generates 3 alternative design approaches (A/B/C) as seeds for the chamber. These are starting points — the chamber can propose entirely new alternatives beyond them.

**Output format:**
```
## Approach A — [Name]
[description] | Key choices: X, Y, Z | Pros: ... | Cons: ...
## Approach B — ...
## Approach C — ...
## Default recommendation: [A/B/C]
```

---

### Deliberation Chamber (Product Champion + Technical Perfectionist)
**File:** `agents/assistant_managers.py`  
**Prompts:** `prompts/product_champion.md`, `prompts/tech_perfectionist.md`

Two assistant managers debate the Manager's plan before any work begins. They run in **parallel each round** via `asyncio.gather()`. The chamber runs until **both agents output their consensus label in the same round**, or until 8 rounds (safety cap forces a final round).

Every non-final round: each agent must propose at least one new "what if we did X instead?" alternative before reacting to the discussion. Different models ensure genuine cognitive diversity rather than echo-chamber agreement.

| Agent | Model | Focus |
|---|---|---|
| Product Champion | `llama3:70b` | UX, completeness, user delight, distribution |
| Technical Perfectionist | `qwen2.5-coder:32b` | Edge cases, platform compatibility, error handling, correctness |

**Round structure:**
- Round 1: Each agent picks a preferred design direction (using Scenario Explorer seeds or a new proposal), states requirements it implies.
- Rounds 2+: Each agent proposes a new alternative, then challenges or builds on the prior discussion.
- Convergence: When both outputs contain `PRODUCT CONSENSUS:` / `TECH CONSENSUS:` in the same round, the chamber closes.
- The Manager receives the full transcript and uses it to refine the plan.

---

### Rejector
**File:** `agents/rejector.py`  
**Model:** `qwen2.5-coder:32b`  
**Prompt:** `prompts/rejector.md`

Reviews the Manager's plan before any workers are spawned. Only reviews plans — not role specs, not gate decisions.

**Checks (in order):**
1. Does the plan have a `### Requirements` section? → If not: `[REJECT]`
2. Are requirements appropriate for the deliverable type? (app → UI framework + launcher; web app → server + URL; etc.) → Missing items: `[REJECT]`
3. Are success criteria specific and verifiable? → Vague criteria: `[MODIFY]`
4. Is scope appropriate? → Over-/under-engineered: `[MODIFY]` or `[REJECT]`

**Pressure escalation:** After 2 rejections, a "critical flaws only" note is appended to the prompt. After 4+, Rejector is told to approve unless the project would produce completely broken output. This prevents infinite loops.

**Output:** `(decision, feedback)` where decision is `"APPROVED"`, `"MODIFY"`, or `"REJECT"`.

---

### Recruiter
**File:** `agents/recruiter.py`  
**Model:** `llama3:70b`  
**Prompt:** `prompts/recruiter.md`

Reads the plan and produces a JSON array of role specs for the **current phase only**. Prior phases' files exist on disk; workers in later phases can use `read_file` and `list_files` to build on them.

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

**Model routing rules (strict):**
- Coding, file creation, UI code → `qwen2.5-coder:32b`
- Text analysis, summaries, classification → `llama3.1:8b`
- Analyzing an existing image file on disk → `llama3.2-vision:latest` (almost never correct)

**`receives_from` rules:** Any role that tests, reviews, or integrates another role's output **must** have `receives_from` set. A tester that never sees the code it's testing will hallucinate.

**Role count discipline:** 1–2 roles for simple tasks, 3 for multi-file projects, 4 only for explicitly multi-component tasks.

---

### Worker
**File:** `agents/worker.py`  
**Model:** Per role spec (typically `qwen2.5-coder:32b` for coding, `llama3.1:8b` for analysis)  

Workers execute their task via a **tool-calling agent loop**. They are not given a sandbox or post-hoc execution — they write files and verify their work themselves using tools.

**Available tools:**

| Tool | Purpose |
|---|---|
| `write_file(path, content)` | Create or overwrite a file in the workspace |
| `read_file(path)` | Read an existing workspace file |
| `list_files()` | List all non-`.aifirm` files in workspace |
| `run_python(code, timeout=30)` | Execute a Python snippet in workspace directory |
| `shell(command, timeout=30)` | Run any shell command in workspace directory |
| `fetch_url(url, max_chars=8000)` | HTTP GET and return response text |

**Tool-calling loop (`chat_with_tools` in `core/ollama_client.py`):**
1. Send model a request with tool schemas attached.
2. Model responds with tool calls (structured `tool_calls` OR JSON-in-content fallback for `qwen2.5-coder:32b`).
3. Each tool is executed; result appended to message history.
4. Repeat until model produces a final text response with no tool calls.
5. Max 20 iterations.

**System prompt structure:**
```
{role backstory}

## Your Deliverable
{role output_format}

## Workspace
Project directory: {workspace}
Use write_file to create each deliverable. Use run_python or shell to verify it works.
When satisfied, respond with a brief summary of what you produced.
```

**Prior outputs:** If `receives_from` is set, the prior role's full output is prepended as context:
```
### From: {title} ({role_id})
{output}
```

**Result dict structure:**
```python
{
    "role_id": str,
    "output": str,           # Model's final summary text
    "sandbox": {
        "ran": bool,
        "exit_code": 0,      # Always 0; real exit codes surface in tool results
        "stdout": "",
        "stderr": "",
        "files_created": []  # All paths passed to write_file
    }
}
```

---

### Secretary
**File:** `agents/secretary.py`  
**Model:** `qwen2.5-coder:32b`  
**Prompt:** `prompts/secretary.md`

Runs between `recruiter_spawn` and `workers`. Sharpens role spec wording — no veto, no restructuring, single pass. If parsing fails, returns original roles unchanged (non-blocking).

**What it fixes:**
- `task` field: replaces generic verbs with project-specific instructions; names exact files
- `output_format` field: ensures it starts with `"Use write_file to save:"` followed by specific file paths
- `backstory` field: leaves alone unless completely generic
- Does **not** change `role_id`, `title`, `model`, or `receives_from`

---

### Verify Node
**File:** `core/graph.py` (`verify_node`)

Runs automatically after workers complete, before the gate review. Reads every file workers wrote and runs checks so the Manager sees real evidence, not just worker self-reports.

**For each `.py` file:**
1. `ast.parse()` → "syntax: OK" or specific error
2. Run with 5s timeout → "run: exit 0", stdout/stderr preview, or "timeout (interactive UI — expected)"

**Output:** `verification_report` list of `{file, content[:4000], checks: [list]}` — passed directly to `manager.review()`.

---

### Phase Pivot Node
**File:** `core/graph.py` (`phase_pivot_node`)

Runs after each `advance_phase`, before the next `recruiter_spawn`. Asks whether what Phase N actually produced changes the approach for Phase N+1.

- Input: remaining plan + files built + verification results
- Output: `[PROCEED]` (next phase unchanged) or `[ADAPT: reason]` (triggers replanning)
- Cost: 1 LLM call per phase transition

---

### Summarizer
**File:** `agents/summarizer.py`  
**Model:** `llama3.1:8b`  
**Prompt:** `prompts/summarizer.md`

Maintains the **Blackboard** — a shared markdown document (`.aifirm/blackboard.md`) that summarizes current project state. Updated automatically when accumulated events exceed `COMPRESS_THRESHOLD` (20) during worker execution.

**Blackboard format:**
```markdown
# Project: <name>
## Goal
## Current Phase
## Active Agents
## Completed Tasks
## Key Decisions
## Last Events
```

Also has `condense_plan(plan)` — compresses a verbose plan to ≤8 display lines when workers start (display only; full plan is still used for execution).

---

## Core Infrastructure

### Ollama Client (`core/ollama_client.py`)
- Connects to `http://127.0.0.1:11434` (Ollama default)
- `chat(model, system, messages)` — single-turn, no tools
- `chat_with_tools(model, system, messages, tools, tool_executor, ...)` — full agent loop
- `_parse_text_tool_calls(content)` — fallback parser for `qwen2.5-coder:32b`, which outputs tool calls as JSON text in `content` rather than structured `tool_calls`
- `load_prompt(name)` — loads `prompts/{name}.md`

### Blackboard (`core/blackboard.py`)
Shared state document at `.aifirm/blackboard.md`. Read by Manager for context during planning and replanning. Written by Summarizer.

### Workspace Safety (`core/workspace.py`)
- `check_safety(cwd)` — blocks system directories, home directory, Desktop root, paths < 3 components deep
- `scan(cwd)` — lists up to 60 files (ignoring `.aifirm`, `.git`, `__pycache__`, `node_modules`, `.venv`) and reads first 800 chars of `README.md` if present

### Logger (`core/logger.py`)
All artifacts written to `<workspace>/.aifirm/logs/`:
- `recruitment.log` — hire/fire/complete events
- `agents/{role_id}_{timestamp}/` — per-agent profile + conversation
- `rejector.log` — all Rejector decisions
- `blackboard_snapshots/` — timestamped blackboard states

### Display (`core/display.py`)
Rich-based live TUI. Singleton `ui` used throughout.

**Layout:**
```
╭── Header: "AI Firm · {task}" ───────────────────────────╮
├── Manager panel (mode: PLANNING / DELIBERATING / PHASE N / REVIEWING)
├── Rejector panel (hidden when empty)
├── Middle row:
│   ├── Recruiter sidebar (38 cols): hire/fire log
│   └── Worker area:
│       ≤4 workers: full panels (stacked, equal height)
│        >4 workers: compact one-line list
├── Gate panel (hidden when empty)
╰── Summarizer panel: event log ──────────────────────────╯
```

Manager panel is dynamically sized during planning (content height + cap). Switches to fixed height once workers are active. Old plan content stays visible while an LLM is thinking.

---

## Worker Execution: DAG Parallelism

Workers in a single phase are sorted topologically by `receives_from` dependencies into **levels**:
- Level 0: roles with no dependencies
- Level N: roles whose dependencies are all in levels < N

Within each level, roles are grouped by model. **Same-model roles serialize** (Ollama queues them). **Different-model roles run in parallel** via `asyncio.gather()`.

Example:
```
backend_developer (qwen2.5-coder)  ──┐
ui_designer       (qwen2.5-coder)    ├─ Level 0 (parallel by model? same model → serialized)
                                     │
integrator        (qwen2.5-coder)  ──┘ Level 1 (depends on both above)
```

---

## Prompts Reference

| File | Used by | Purpose |
|---|---|---|
| `prompts/manager.md` | Manager | Planning, refinement, gate review modes |
| `prompts/scenario_explorer.md` | Scenario Explorer | Generate 3 alternative design seeds |
| `prompts/product_champion.md` | Product Champion | UX/product advocacy in chamber |
| `prompts/tech_perfectionist.md` | Technical Perfectionist | Technical correctness advocacy in chamber |
| `prompts/recruiter.md` | Recruiter | Role spec generation, model routing rules |
| `prompts/rejector.md` | Rejector | Plan validation rules |
| `prompts/summarizer.md` | Summarizer | Blackboard maintenance |
| `prompts/phase_pivot.md` | Phase Pivot | Inter-phase adaptation check |

---

## Models in Use

### Firm infrastructure (always loaded)

| Model | RAM | Used for |
|---|---|---|
| `llama3:70b` | ~40GB | Manager, Recruiter, Product Champion, Scenario Explorer, Phase Pivot |
| `qwen2.5-coder:32b` | ~20GB | Secretary, Rejector, Technical Perfectionist, Workers (coding) |

### Additional worker models (loaded within RAM budget)

The session RAM budget is 75GB. With 60GB used by firm infrastructure, remaining slots are filled greedily:

| Model | RAM | When used for workers |
|---|---|---|
| `llama3.1:8b` | ~5GB | Fast analysis, summaries, lightweight text tasks; also used by Summarizer |
| `llama3.2-vision:latest` | ~8GB | Only if a worker role explicitly analyses an existing image file on disk |
| `qwen2.5-coder:7b` | ~5GB | Fast simple coding if available |

The Recruiter is told which models are available for the session and routes accordingly. `llama3:70b` can also be used for worker roles that require complex reasoning (architecture design, documentation, analysis) rather than code production.

All models must be pulled via `ollama pull <model>` before use.

---

## File Structure

```
AI_firm/
├── main.py                    Entry point; safety check, init, run graph
├── bin/aifirm                 Shell launcher script
├── agents/
│   ├── manager.py             Plan, refine, review, write_readme
│   ├── assistant_managers.py  Chamber: Product Champion + Technical Perfectionist
│   ├── scenario_explorer.py   Generate 3 alternative design seeds before chamber
│   ├── recruiter.py           Spawn role specs for current phase
│   ├── secretary.py           Sharpen role spec wording (post-recruiter, pre-worker)
│   ├── worker.py              Tool-calling agent loop + 6 tools
│   ├── rejector.py            Plan validation (plan review only)
│   └── summarizer.py          Blackboard maintenance + plan condensing
├── core/
│   ├── graph.py               LangGraph state machine (all nodes + edges)
│   ├── ollama_client.py       Async Ollama wrapper + tool-calling loop
│   ├── models.py              Model catalog + RAM budget computation
│   ├── blackboard.py          Shared state document I/O
│   ├── sandbox.py             Python code extraction + workspace exec (legacy)
│   ├── workspace.py           Safety check + file scan
│   ├── logger.py              Disk logging of all artefacts
│   └── display.py             Rich TUI (live panels)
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

1. **Tool-calling worker loop** — Workers iterate requesting tools (write_file, run_python, etc.) until they produce a final response. No post-hoc sandbox extraction.

2. **Phase-gated execution** — Multi-step projects run one phase at a time. Gate reviews real file contents before advancing.

3. **Verification before gate** — `verify_node` always runs between workers and gate. Manager sees syntax errors and runtime results, not just worker summaries.

4. **Dynamic chamber** — Deliberation runs until genuine convergence (both consensus labels in same round), up to 8 rounds. Every round must propose new "what if" alternatives.

5. **Model diversity in chamber** — Product Champion (llama3:70b) and Technical Perfectionist (qwen2.5-coder:32b) have different training → different blind spots → more genuine disagreement.

6. **Secretary sharpening** — After Recruiter spawns roles, Secretary rewrites vague task/output_format fields to be project-specific and file-explicit. Non-blocking (falls back to original on parse failure).

7. **RAM budget model selection** — On first run, `compute_allowed_models(75GB)` determines which models are available. Always-loaded models (60GB) are baseline; remaining budget fills greedily. Recruiter is told exactly which models to use.

8. **Competitive research** — Before deliberation opens, the Product Champion uses `fetch_url` to research similar products and competitors (DuckDuckGo + targeted pages). Research findings are injected into every chamber round.

9. **Chamber quality gate** — Before any phase advances (or final approval), both chamber agents review the actual artifacts. If either flags `[PHASE_ISSUES]`, the phase is reworked. Only when both say `[PHASE_OK]` does the project move forward.

10. **No hard revision cap** — Revision cap raised to 15 per phase. The system iterates until the chamber is genuinely satisfied. The cap is a safety net, not a normal exit.

11. **Workspace cleanup** — After each phase passes chamber review, `__pycache__`, `*.pyc`, `.DS_Store`, and stale revision files are removed automatically before phase advance.

12. **Phase pivot** — After each phase completes, a reflection step checks whether what was built suggests a better approach for the next phase.

13. **Pressure escalation** — Rejector's acceptance threshold lowers after repeated challenges to prevent infinite replanning loops.

14. **Topological DAG parallelism** — Workers execute in dependency order; same-model roles serialize naturally through Ollama's queue, different-model roles run in parallel.

15. **Lazy display** — Panels appear only when active. >4 workers collapses to compact list. Manager panel is dynamic height during planning.

16. **Workspace isolation** — All project files written to current directory. `.aifirm/` holds logs, blackboard, and internal state.
