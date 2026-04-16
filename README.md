# AI Firm — Agent Orchestration System

AI Firm is a local-first agent orchestration system that runs like a software company: it plans work, hires and fires specialist agents dynamically, allocates models based on real hardware limits, reviews execution through multiple gates, and keeps memory across runs. Everything runs on local models through [Ollama](https://ollama.ai), so the system is designed around practical orchestration, resource elasticity, and long-lived project state rather than single-shot prompting.

What makes it unique is the combination of firm-like operating structure and systems behavior. It does not just call “an agent”; it routes work into different modes, surveys installed models, decides which ones can stay resident concurrently, swaps heavier models on demand, staffs only the roles needed for the current phase, and uses deliberation, rejection, verification, and resume checkpoints to keep small and mid-sized local models coordinated. In short: AI Firm is trying to behave less like one chatbot and more like a compact local organization.

---

## Key Features

- **Firm-mode execution** — Tasks move through routing, planning, chamber review, rejection, staffing, execution, verification, and summarization instead of a single monolithic prompt.
- **Dynamic hiring and firing** — Workers are recruited per phase, dismissed when their phase is done, and replaced or revised when verification fails.
- **Hardware-aware elasticity** — Startup surveys installed models and available RAM, then marks models as concurrent or on-demand so the runtime can scale ambition to the machine it is actually on.
- **Mode-aware behavior** — DIRECT, CONSULT, QUICK, and BUILD take different execution paths, so a one-shot operational task does not have to look like a full product build.
- **Persistent local memory** — The firm keeps cross-run memory, task memory, trend tracking, tool-experience memory, and a local semantic knowledge base, then injects relevant history back into planning.
- **Interrupt-aware resume chain** — Interrupted runs can now resume from stable checkpoints instead of always restarting from a blank run.
- **Live operator steering** — During BUILD execution, new user directives can be injected without tearing down the active run.
- **Local-first deployment** — Runs on local Ollama models, keeps its database in-repo, and does not require cloud API keys.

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
- `chromadb` and `sentence-transformers` are optional — if not installed the knowledge base degrades gracefully and KB context is simply omitted from prompts.

---

## Quick Start

Launch `AI Firm.app` (or `python main.py`), enter a task and workspace directory in the startup dialog. You can adjust per-model context window sizes (num_ctx) here; all installed models are available to workers automatically — no manual enable/disable needed. All output files are written to the chosen workspace; internal state/logs go to `.aifirm/` inside it.

Once the window opens the firm runs as a **persistent conversation loop**. Type any follow-up message in the input bar at the bottom of the window and press Enter or click **Send**:

- **DIRECT** — General questions are answered in the Manager panel immediately. Type another message to continue chatting.
- **CONSULT** — Design/review questions get a structured recommendation in the Manager panel. Reply naturally (e.g. *"build it"*) to escalate to the full pipeline.
- **BUILD** — The full multi-agent pipeline runs. The input bar **stays enabled** during BUILD — use it to inject live directives. The Manager picks them up at its next invocation (replan, review, or refocus). When BUILD finishes, all panels clear and a large **TASK FINISHED** banner appears (red on error).

**Web fetch toggle:** The startup dialog now includes an **Online research** checkbox. It is off by default, and it controls both the planning-time researcher browsing step and worker access to `fetch_url` for the current app session. If you want a different default before the GUI opens, you can still launch with `AIFIRM_ENABLE_WEB_FETCH=1`.

**Live directive injection (BUILD mode):** While workers are running, type a message in the input bar and press Enter. The directive is written to `task_memory.md` with a `[PENDING]` tag. At the Manager's next invocation the directive is prepended to the prompt. After the LLM responds, the tag is updated to `[PROCESSED: <timestamp>]`. Worker execution is never interrupted — the directive is consumed at the next natural Manager cycle.

**Git integration:** On the first BUILD run in a workspace, AI Firm checks for a configured git remote. If none is found, a non-blocking yellow banner appears above the main panels. Enter a GitHub URL and click **Connect** to link the repo. From that point forward, every completed phase is committed (`feat(phase-N): ...`) and the final task end is committed (`chore(task-done):` or `fix(task-failed):`). All commits push automatically if a remote is configured.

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
    ├─ QUICK ───→ quick_action → quick_verify → quick_phase_summarize → summarize → END
    │               (one-shot operational lane; no full planning chamber)
    │
    └─ BUILD ──→ manager_plan    ← reads firm_memory, history_trend, KB; writes constitution,
                    │               task_memory, grand_plan (chief model only); git check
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
                              │               (input bar enabled for live directives)
                        tripwire_check       ← Checks if any briefing tripwire was hit
                              │
                        worker_verify        ← Per-worker verify/revise loop
                              │
                            verify           ← Syntax + execution checks on all written files
                              │
                             gate            ← Manager reviews milestone; classifies obstacles;
                              │                injects [DRIFT CORRECTION] at retry_count ≥ 3
             ┌────────────────┼────────────────┬──────────────────┐
         APPROVED         PHASE_COMPLETE    NEEDS_REVISION      FAILED
             │                 │             (cap: 5 revisions)    │
         phase_review     phase_review     manager_plan_revision  recruiter_spawn
             │ OK               │ OK                              (respawn phase)
           cleanup           cleanup
             │                 │
           readme         advance_phase     ← git commit for completed phase
             │                 │
          summarize    phase_summarize      ← zero-LLM: writes phase history, history_trend,
             │                 │               failure log; deadloop detection
            END        drift_detector       ← checks next phase vs constitution (llama3.1:8b)
                              │
                     [ON_TRACK] [DRIFTING]
                          │         │
                     phase_pivot  manager_refocus → recruiter_spawn
                          │
                    [PROCEED] [ADAPT]
                         │       │
                   recruiter  manager_plan_revision

          summarize (end of run)
              └── appends firm_memory.md, pattern_library.md, history_trend.md, boards
              └── harvests KB patterns from phase history (ChromaDB + Obsidian vault)
              └── writes FAILURE_REPORT_<ts>.md on FAILURE outcome
              └── archives task_memory.md → .aifirm/archive/
              └── final git commit (chore/fix)
```

**Key routing rules:**
- `explore_and_research` only runs on the *initial* plan. Revisions skip straight to `rejector_plan`.
- `gate → advance_phase` only fires when the Manager declares `[PHASE_COMPLETE]` (milestone met, more phases remain).
- `revision_count` caps at 5 per phase; at cap → force `summarize`.
- `rejector_plan_count` drives pressure escalation: after 2+ challenges, Rejector's threshold lowers.
- `advance_phase` resets `revision_count` and `obstacle_retry_count` to 0 so each phase gets a fresh budget.
- `phase_summarize_node` is a zero-LLM node — no model call, pure data harvest from existing state.
- `drift_detector` runs on every phase transition; on `DRIFTING` routes to `manager_refocus` (single-pass correction) instead of `phase_pivot`.

---

## State Architecture

All nodes read from and write to a shared `FirmState` TypedDict (LangGraph):

| Field | Type | Description |
|---|---|---|
| `task` | `str` | User's original request |
| `workspace` | `str` | Absolute path where workers write files |
| `workspace_scan` | `dict` | Existing file list + README excerpt + `meta_files` list |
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
| `grand_plan` | `str` | Content of `grand_plan.md`; written by chief model only, read by others |
| `git_status` | `dict` | `{initialized, remote, branch}` — populated in `manager_plan_node` |
| `git_remote_pending` | `bool` | True when user has been alerted but not yet provided a remote URL |
| `phase_just_completed` | `bool` | Set by `advance_phase_node`; cleared by `phase_summarize_node` |
| `phase_outcome` | `str` | `"SUCCESS"` or `"FAILURE"` — set by `advance_phase_node` / gate failure path |
| `phase_failure_cause` | `str` | Populated by gate_node when outcome is FAILED |
| `phase_failure_resolution` | `str` | Populated by Manager after a phase recovery |
| `force_escalation` | `bool` | Set to True by deadloop detection (3+ PHASE_FAILURE on same phase) |

---

## Agents

### Router
The Router is the traffic controller for the whole firm. It decides whether a request is a direct question, a consulting-style advisory task, a quick operational action, or a full build. That first classification keeps the system from paying full planning cost on tasks that should be answered or executed quickly.

### Consult
The Consult path handles recommendation-only work. Instead of building immediately, it produces an assessment, a suggestion, and a clear indication of whether the task should escalate into BUILD. This lets AI Firm act like a technical advisor when implementation is not yet the right next step.

### Manager
The Manager is the central orchestrator and the closest thing AI Firm has to an operating executive. It writes the initial plan, refines it after chamber review, handles revision cycles, reviews phase outcomes at the gate, and writes the final README. On resumed runs, the Manager is expected to honor the locked prior plan unless the saved resume context proves that plan is no longer valid.

### Scenario Explorer + Research
These two planning aides run in parallel before deliberation. Scenario Explorer generates alternative solution paths so the chamber has real options to compare, while Research looks outward for relevant external context and writes useful findings into the local knowledge base. Together they make planning broader and less myopic than a single-manager pass.

### Deliberation Chamber
The chamber is a structured internal debate between product-facing and technical perfectionist viewpoints. Its job is not to build anything directly, but to stress-test the Manager’s plan, surface hidden requirements, and force tradeoffs into the open before execution begins. This is one of the project’s most “firm-like” behaviors.

### Rejector
The Rejector is the pre-execution gatekeeper. It challenges plans that are structurally weak, under-specified, or mis-scoped, and it applies increasing pressure to avoid endless replanning loops. The Rejector exists so the firm can say “this is not ready yet” before wasting execution budget on a bad plan.

### Recruiter
The Recruiter converts the current phase of the plan into concrete worker roles. It chooses how many workers are needed, what each one should own, and which installed model best fits each role, taking hardware constraints and tool capability into account. In practice, this is where AI Firm’s dynamic hiring and hardware-aware elasticity become visible.

### Secretary
The Secretary is a clarifier rather than a decision-maker. It rewrites role briefs so workers get sharp, concrete instructions, and on revision cycles it maps gate complaints back onto the roles that must fix them. That keeps the execution layer precise without adding another heavyweight approval step.

### Workers
Workers are the production staff. They use file, shell, Python, and fetch tools to create artifacts, inspect the workspace, run checks, and complete the actual implementation work. Their prompts include constitution constraints, gate feedback, verification failures, and resume context so they behave like contributors continuing a project rather than isolated one-shot coders.

### Verifiers and Reviewers
After workers finish, AI Firm runs multiple review layers: per-worker verification loops, file-level verification, Manager gate review, and chamber phase review. These layers are what turn the system from “agents producing output” into an orchestration system with quality control, escalation, and rework paths.

### Summarizer
The Summarizer maintains the blackboard, condenses plans for display, and harvests outcomes into memory when phases or runs complete. It is the firm’s continuity layer: it keeps the state legible to future planning calls, updates trend history, and now works alongside the resume chain so interrupted work can restart with context instead of amnesia.

At end of run (`summarize_node`), harvests to persistent firm memory:
1. Appends a structured entry to `firm_memory.md` (outcome, phase count, rejector loops, key learnings, tags)
2. Appends to `pattern_library.md` only when a rejection or gate failure occurred (not on clean runs)
3. Appends one row to `success_board.md` or `failure_board.md` based on gate verdict
4. Appends `TASK_COMPLETE` or `TASK_FAILED` to `history_trend.md`
5. If outcome is FAILURE: writes `meta/reports/FAILURE_REPORT_<timestamp>.md` with full phase history, root cause, and suggested next steps
6. Parses `## Phase History` from `task_memory.md` and stores `FAILURE_RECOVERY` and `CODING` patterns into the ChromaDB knowledge base
7. Archives `task_memory.md` to `.aifirm/archive/<date>_<slug>.md` and resets it
8. Makes a final git commit (`chore(task-done):` or `fix(task-failed):`) and pushes if a remote is configured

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

---

### Firm Memory (`core/firm_memory.py`)

Persistent memory across runs. Initialised at startup via `firm_memory.init(workspace)`.

**Global firm-level files** (`database/` in this repo):

| File | Purpose |
|---|---|
| `firm_memory.md` | Append-only cross-run log. Outcome, phase count, rejector loops, learnings, tags. |
| `history_trend.md` | Tabular event log. Columns: Timestamp, Task, Phase, Event Type, Description, Resolution. Event types: `PHASE_SUCCESS`, `PHASE_FAILURE`, `GATE_LOOP`, `TASK_COMPLETE`, `TASK_FAILED`, `DEADLOOP_DETECTED`, `ESCALATION`. |
| `pattern_library.md` | Indexed known patterns under section headers. Written only on failure or rejection. |
| `success_board.md` | Table of successful runs: date, task, phase, what worked, tags. |
| `failure_board.md` | Table of failed runs: date, task, phase, what failed, recovery action, tags. |

**Per-task files** (`<workspace>/.aifirm/`):

| File | Purpose |
|---|---|
| `task_memory.md` | Per-run working memory. Seven sections: Task Snapshot, Live User Directives, Key Decisions Made, Phase History, Active Constraints, Unresolved Questions, Failure Log. |
| `grand_plan.md` | Strategic overview written by the chief model at planning time. Contains: Mission, Strategic Phases Overview, Key Risks, Definition of Done, Escalation Log. Read-only for all non-chief model invocations. |
| `task_constitution.md` | Immutable task contract (see below). |
| `archive/<date>_<slug>.md` | Archived `task_memory.md` from each completed run. |

**Key functions:**
- `inject_user_directive(text)` — appends a `[PENDING]` bullet to `## Live User Directives`
- `load_pending_directives()` — returns all `[PENDING]` entries as a formatted block (read-only)
- `mark_directives_processed()` — replaces `[PENDING]` with `[PROCESSED: <ts>]`
- `append_phase_history(...)` — structured block under `## Phase History`
- `append_failure_log(phase_num, cause, last_gate_feedback)` — structured block under `## Failure Log`
- `write_grand_plan(...)` / `read_grand_plan()` / `append_grand_plan_escalation(...)`
- `append_history_trend(...)` / `check_deadloop(...)` / `read_history_trend(n)`

**Task Constitution** — written once by `manager_plan_node` at the start of each run, never modified afterward. Contains:
- **Primary Objective** — one paragraph, concrete and specific
- **Definition of Done** — verifiable checklist
- **Hard Constraints** — rules about phase creation and tech stack
- **What This Task Is NOT** — explicit drift guardrails

The constitution is injected into the system prompts of Manager (all calls), Rejector, and all Workers via `firm_memory.get_constitution()`.

---

### Git Manager (`core/git_manager.py`)

Synchronous git integration using `subprocess`.

| Function | Purpose |
|---|---|
| `check_status(workspace)` | Returns `{initialized, remote, branch}` dict |
| `ensure_gitignore(workspace)` | Appends missing entries to `.gitignore` (chroma/, logs/, `*.pyc`, `.env`, etc.) |
| `setup_remote(workspace, url)` | Inits repo if needed, sets origin, makes initial commit if no history, pushes |
| `commit_phase(workspace, phase_num, phase_name, summary, task_slug)` | Stages all, commits with `feat(phase-N): <name>` + AI-Firm trailers, pushes if remote set |
| `commit_task_end(workspace, task_slug, success)` | Final commit: `chore(task-done):` or `fix(task-failed):`, pushes if remote set |
| `get_short_hash(workspace)` | Returns `git rev-parse --short HEAD` or empty string |

All git operations are non-blocking to BUILD execution — failures are logged as dim events and never abort the pipeline.

---

### Knowledge Base (`core/knowledge.py`)

ChromaDB + Obsidian vault for semantic recall across runs. Degrades gracefully if `chromadb` or `sentence-transformers` are not installed.

**Storage** (`database/knowledge/`):
- `chroma/` — ChromaDB persistent client (excluded from git)
- `vault/` — Obsidian vault with folders: `Inbox/`, `Facts/`, `Patterns/`, `Tasks/`, `Firm/`, `Templates/`

**Embedding model:** `all-MiniLM-L6-v2` — ~80MB, fully local, no API key.

**Collections:** `facts` (from researcher URL fetches, when enabled) and `patterns` (from phase outcomes).

| Method | Purpose |
|---|---|
| `add_fact(content, source, tags, task)` | Embeds + stores in `facts` collection; writes Obsidian note to `vault/Facts/` |
| `add_pattern(content, pattern_type, tags, outcome)` | Embeds + stores in `patterns` collection; writes Obsidian note to `vault/Patterns/` |
| `query(query_text, collection, n_results, tag_filter)` | Semantic search; tag filtering post-query; returns sorted `{content, metadata, collection, distance}` list |
| `format_for_prompt(query_text, tags, max_tokens=800)` | Returns formatted markdown block for Manager prompt injection; truncates at 800 token budget |

**When data is added:**
- `facts` — after each researcher URL fetch (`agents/researcher.py`) when web fetch is enabled
- `patterns` — at end of run from `## Phase History` in `task_memory.md`: `FAILURE_RECOVERY` for phases with root cause + resolution; `CODING` for phases with good practice noted

**When data is read:**
- Every initial Manager plan call — `format_for_prompt()` is called with task text and extracted tags; result appended to `firm_context`; capped at 800 tokens; skipped entirely if KB is empty or unavailable

The `kb()` singleton is module-level and shared across all agents in a session.

---

### Workspace (`core/workspace.py`)
- `check_safety(cwd)` — blocks system directories, home directory, Desktop root, paths < 3 components deep
- `initialize_workspace_dirs(workspace)` — creates `meta/tests/`, `meta/test_results/`, `meta/reports/`, `meta/jsons/` before any agent runs
- `scan(cwd)` — lists up to 60 files (ignoring `.aifirm`, `.git`, `__pycache__`, `node_modules`, `.venv`) and reads first 800 chars of README if present; also appends up to 20 files found in `meta/` subdirectories

---

### Blackboard (`core/blackboard.py`)
Shared state document at `.aifirm/blackboard.md`. Read by Manager during planning and replanning. Written by Summarizer. Distinct from `task_memory.md` — the blackboard is the Summarizer's compressed view of current agent state, while task memory is a structured goal+decision log.

---

### Logger (`core/logger.py`)
All artifacts written to `<workspace>/.aifirm/logs/`:
- `recruitment.log` — hire/fire/complete events
- `agents/{role_id}_{timestamp}/` — per-agent profile + conversation
- `rejector.log` — all Rejector decisions (including `[STRUCTURAL_FAST_PASS]`)
- `blackboard_snapshots/` — timestamped blackboard states

---

### Display (`core/gui.py` / `core/display.py`)
`core/gui.py` is the primary display — a PySide6 window driven by the `FirmDisplay` singleton (`ui`). `core/display.py` is the legacy terminal fallback (Rich-based TUI); it exposes an identical public API.

`FirmDisplay` owns an `asyncio.Queue` that the input bar writes to during normal (non-BUILD) mode. During BUILD mode, `_build_mode = True` and the send handler routes input to `firm_memory.inject_user_directive()` instead — the directive is written to `task_memory.md` and the queue is not touched. `await ui.get_user_input()` suspends the conversation loop until the user presses Enter during non-BUILD phases. `ui.show_task_complete(message, is_error)` clears all live panels, resets `_build_mode` to False, and renders a large banner in the Summarizer box.

The **git alert banner** sits above the main splitter layout. It appears non-blocking when no git remote is configured, contains a URL input field and Connect button, and disappears on successful remote setup. The `set_workspace(path)` setter gives the banner access to the workspace path for git operations.

---

## Worker Execution: DAG Parallelism

Workers are sorted topologically by `receives_from` into levels. Within each level, different-model roles run in parallel via `asyncio.gather()`; same-model roles serialize through Ollama's queue.

---

## Workspace Layout

All AI Firm metadata is kept out of the workspace root. After the first BUILD run, the workspace looks like:

```
<workspace>/
├── <your project files>
├── meta/
│   ├── tests/           test_*.py and *_test.py files (auto-redirected)
│   ├── test_results/    *_results.md, *_report.md, test_output*.md
│   ├── reports/         gate_report*, phase_report*, summary*.md,
│   │                    FAILURE_REPORT_<timestamp>.md
│   └── jsons/           gate_feedback.json, plan.json, *_state.json, *feedback*.json
└── .aifirm/
    ├── task_memory.md
    ├── grand_plan.md
    ├── task_constitution.md
    ├── blackboard.md
    ├── gate_feedback.json   (cleared after each phase)
    ├── archive/
    └── logs/
```

The `meta/` redirect is transparent to workers — they write `test_calculator.py` and it lands in `meta/tests/test_calculator.py`. The workspace root stays clean.

---

## Models in Use

### Firm infrastructure (always used)

Infrastructure roles are assigned dynamically at startup based on parameter size tiers — no specific model names are required.

| Tier | Roles | Examples |
|---|---|---|
| Largest (T1/T2, 50B+) | Manager (chief), Recruiter, Product Champion, Scenario Explorer | `llama3.3:70b` (~42 GB) |
| Mid (T3/T4, 10–50B) | Secretary, Rejector, Technical Perfectionist, Summarizer | `qwen2.5-coder:32b` (~19 GB) |
| Smallest (T5, <10B) | Router | `llama3.1:8b` (~5 GB) |

The T1 manager model is stored as `CHIEF_MODEL_NAME` in `core/models.py`. Only invocations where `get_model("manager") == CHIEF_MODEL_NAME` are allowed to write `grand_plan.md`. All other Manager invocations read it as a read-only context block.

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
├── requirements.txt           Python dependencies (includes chromadb, sentence-transformers)
├── agents/
│   ├── router.py              Task classifier (DIRECT / CONSULT / QUICK / BUILD)
│   ├── consult.py             Single-pass assessment for CONSULT-tier tasks
│   ├── manager.py             Plan, refine, review, write_readme; directive injection
│   ├── assistant_managers.py  Chamber: pre-mortem deliberation + phase review
│   ├── scenario_explorer.py   Generate 3 alternative design seeds
│   ├── researcher.py          Competitor research (fetch_url loop); stores facts in KB
│   ├── recruiter.py           Spawn role specs for current phase
│   ├── secretary.py           Sharpen role spec wording (post-recruiter, pre-worker)
│   ├── worker.py              Tool-calling agent loop + 6 tools + meta-path redirect
│   ├── rejector.py            Plan validation with structural fast-pass
│   └── summarizer.py          Blackboard maintenance + plan condensing
├── core/
│   ├── graph.py               LangGraph state machine (all nodes + edges)
│   ├── ollama_client.py       Async Ollama wrapper + per-model num_ctx limits
│   ├── models.py              Model catalog + RAM budget + CHIEF_MODEL_NAME
│   ├── blackboard.py          Shared state document I/O (per-run)
│   ├── firm_memory.py         Persistent cross-run memory (constitution, task_memory,
│   │                          grand_plan, history_trend, directives, phase history)
│   ├── resume_state.py        Interrupted-run checkpoints, resume index, resume briefs
│   ├── git_manager.py         Git integration (check, setup, phase commits, task-end commit)
│   ├── knowledge.py           ChromaDB + Obsidian vault KB (facts, patterns, semantic query)
│   ├── sandbox.py             Python code extraction + workspace exec (legacy)
│   ├── workspace.py           Safety check + initialize_workspace_dirs + file scan
│   ├── logger.py              Disk logging of all artefacts
│   ├── display.py             Rich TUI (live panels) — GUI mode
│   ├── display_terminal.py    Terminal fallback display
│   └── gui.py                 PySide6 window, startup dialog, input bar, BUILD directive mode,
│                              git alert banner, set_build_mode, set_workspace
└── prompts/
    ├── manager.md
    ├── scenario_explorer.md
    ├── product_champion.md
    ├── tech_perfectionist.md
    ├── recruiter.md
    ├── secretary.md
    ├── rejector.md
    ├── summarizer.md           (includes ## Output Requirements for specific failure/success phrasing)
    └── phase_pivot.md
```

---

## Memory & Knowledge

AI Firm maintains two complementary memory systems:

### File-based memory

**Global** (`database/`):
- `firm_memory.md` — append-only cross-run log
- `history_trend.md` — tabular event log with columns: Timestamp, Task, Phase, Event Type, Description, Resolution
- `pattern_library.md` — known planning and code patterns (written only on failure/rejection)
- `success_board.md` / `failure_board.md` — structured outcome tables

**Per-task** (`<workspace>/.aifirm/`):
- `task_memory.md` — 7-section working memory: Task Snapshot, Live User Directives, Key Decisions Made, Phase History, Active Constraints, Unresolved Questions, Failure Log
- `grand_plan.md` — strategic overview written once by the chief model; includes Escalation Log
- `task_constitution.md` — immutable task contract
- `tool_usage_log.jsonl` — raw per-run tool telemetry from workers and researcher

### Obsidian + ChromaDB knowledge base (`database/knowledge/`)

Open **`database/knowledge/vault/`** as a vault in Obsidian to browse accumulated facts and patterns visually. The vault contains:
- `Facts/` — notes from researcher URL fetches (source URL, task, tags, date in frontmatter)
- `Patterns/` — notes from phase outcomes (pattern type, outcome, tags)
- `Templates/` — `fact_template.md` and `pattern_template.md` with YAML frontmatter

The ChromaDB semantic index at **`database/knowledge/chroma/`** is automatically excluded from git via `.gitignore`.

The Manager injects relevant KB entries at every initial planning call, capped at 800 tokens. The injection is skipped entirely if the KB is empty or `chromadb`/`sentence-transformers` are not installed.

### Tool experience memory

AI Firm also keeps a dedicated tool-experience layer. Raw tool calls are logged exactly in `.aifirm/tool_usage_log.jsonl`, while only high-signal lessons are promoted into `database/tool_memory.md`. Those distilled experiences are then injected back into planning and, when relevant, into worker execution prompts so the firm can improve how it chooses and sequences tools over time.

---

## Key Design Patterns

1. **Persistent conversation loop** — `run_firm` never exits until the window closes. After each graph run (DIRECT answer, CONSULT recommendation, or BUILD completion) the loop calls `await ui.get_user_input()`, re-enables the input bar, and waits for the next message. The firm acts as a chatbot for questions and as a builder for implementation tasks — in the same session.

2. **Router first** — Every message is classified into DIRECT, CONSULT, QUICK, or BUILD before any planning. QUICK gives one-shot operational work a lighter path instead of forcing the full build pipeline.

3. **BUILD completion banner** — When a BUILD pipeline finishes (or errors), all panels are cleared and a large coloured banner appears in the Summarizer box: green "TASK FINISHED" on success, red "ERROR" on exception. `_build_mode` is reset to False and the input bar returns to normal queue mode.

4. **Pre-mortem deliberation** — Round 1 forces both chamber agents to identify concrete failure modes before proposing solutions. Subsequent rounds converge on revisions (max 8 rounds, `force_final` on round 7).

5. **Parallel exploration + research** — Scenario Explorer and competitor research run concurrently (`asyncio.gather`), cutting the pre-deliberation wait roughly in half.

6. **Rejector structural fast-pass** — Structurally complete plans (all 4 required markers present) are approved without an LLM call on the first attempt.

7. **Bounded context windows** — `num_ctx` is set per model on every API call. Keeps VRAM predictable and allows multiple models to be loaded concurrently.

8. **Tool-calling worker loop** — Workers iterate requesting tools until they produce a final response. No post-hoc sandbox extraction.

9. **Phase-gated execution** — Multi-step projects run one phase at a time. Gate reviews real file contents before advancing.

10. **Verification before gate** — `verify_node` always runs between workers and gate. Manager sees syntax errors and runtime results, not just worker summaries.

11. **Model diversity in chamber** — Product Champion and Technical Perfectionist have different training → different blind spots → more genuine disagreement.

12. **Secretary sharpening** — After Recruiter spawns roles, Secretary rewrites vague task/output_format fields to be project-specific and file-explicit.

13. **Dynamic model selection** — All installed tool-capable models are available to the Recruiter. The hardware survey annotates each as *concurrent* or *on-demand*. Concurrent models preferred for parallel workers to avoid swap delays.

14. **Chamber quality gate** — Before any phase advances or final approval, both chamber agents review actual artifacts. Only when both say `[PHASE_OK]` does the project move forward.

15. **Workspace cleanup** — After each phase passes chamber review, `__pycache__`, `*.pyc`, `.DS_Store`, and stale revision files are removed automatically.

16. **Phase pivot** — After each phase completes, a reflection step checks whether what was built suggests a better approach for the next phase.

17. **Pressure escalation** — Rejector's acceptance threshold lowers after repeated challenges to prevent infinite replanning loops.

18. **Topological DAG parallelism** — Workers execute in dependency order; same-model roles serialize through Ollama's queue, different-model roles run in parallel.

19. **Task Constitution** — An immutable contract written once at plan time and injected into Manager, Rejector, and Worker system prompts on every call. Anchors all agents to the original objective throughout a multi-phase run.

20. **Obstacle classification** — Gate failures are classified as `ENVIRONMENT`, `SCOPE`, or `LOGIC`. At `obstacle_retry_count >= 3`, a `[DRIFT CORRECTION]` is automatically injected into the replanning feedback.

21. **Drift detection on phase advance** — After every `advance_phase`, a lightweight 8B check compares the proposed next step against the constitution's primary objective. `DRIFTING` triggers `manager_refocus` (one targeted correction pass) rather than a full replanning cycle.

22. **Cross-run learning** — `firm_memory.md` is an append-only log. Each completed run contributes outcome data, learnings, and outcome board rows that inform the Manager's initial plan on subsequent runs.

23. **Workspace directory hygiene** — `meta/` subdirectories are created before any agent runs. Workers silently redirect test files, reports, and JSON outputs there. The workspace root stays clean regardless of what workers produce.

24. **Live user directive injection** — During BUILD, the input bar remains enabled. Messages sent during execution are written to `task_memory.md` as `[PENDING]` directives. At every Manager invocation (plan, replan, review) the directives are prepended to the prompt and marked `[PROCESSED]` after the LLM responds. Workers are never interrupted.

25. **Phase summarize (zero-LLM)** — After every phase transition, a dedicated node harvests outcome data and writes to `task_memory.md` phase history, the global `history_trend.md`, and firm memory. No model call. Detects deadloops (3+ consecutive PHASE_FAILURE on the same phase) and sets `force_escalation = True`.

26. **Grand plan / chief model separation** — The T1 (largest) model writes `grand_plan.md` once at planning time. All subsequent Manager invocations (execution model tier) read it as a read-only context block. Escalations are appended via `append_grand_plan_escalation()` with a modification counter and timestamp.

27. **Git auto-commit** — Every completed phase produces a `feat(phase-N): <name>` commit with AI-Firm trailers. Task end produces a final `chore(task-done):` or `fix(task-failed):` commit. All commits push automatically if a remote is configured. A non-blocking banner prompts for a remote URL when none is set.

28. **Semantic knowledge base** — ChromaDB + `all-MiniLM-L6-v2` embeds research facts and phase-outcome patterns locally (~80MB). Manager injects the top-8 relevant results at planning time (capped at 800 tokens). Researcher adds facts from URL fetches. Summarizer adds patterns from phase history at run end. Obsidian vault mirrors all entries for human review.

29. **Failure reporting** — On any FAILURE outcome, `summarize_node` writes `meta/reports/FAILURE_REPORT_<timestamp>.md` containing the full phase history, root cause, gate revision count, last gate feedback (capped at 1200 chars), and suggested next steps.

30. **Interrupt resume chain** — Interrupted runs write a narrow checkpoint chain under `.aifirm/resume/` with `run_state.json`, phase checkpoints, an event log, and a human-readable `resume_brief.md`. On relaunch, AI Firm can offer to resume the latest interrupted run for the same normalized task and workspace instead of planning from scratch.
