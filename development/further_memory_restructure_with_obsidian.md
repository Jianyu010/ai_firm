# AI Firm v3 — Implementation Instructions for Claude Code

## Before You Start

Read these files first to understand what already exists:
- `core/firm_memory.py` — extend only; do not rewrite
- `core/logger.py` — no changes needed; already routes correctly to `.aifirm/logs/`
- `core/graph.py` — all new nodes and new `FirmState` fields go here
- `core/gui.py` — find the specific input-bar disable call; do not rewrite the whole file
- `core/workspace.py` — add alongside existing `check_safety` and `scan`

**Key constraints:**
- Do NOT touch: `workers`, `verify_node`, `gate_node`, `phase_pivot_node`, `cleanup_node`, `agents/rejector.py`, `agents/router.py`, `core/models.py` (except one addition), `core/logger.py`, `core/blackboard.py`
- Extend existing functions; only rewrite `write_task_memory()` body (keep signature)
- `firm_memory._extract_tags()` is used by multiple new functions — leave it unchanged

---

## Workstream 1 — Directory Organization

**Goal:** Workspace root stays clean. All metadata goes into `meta/` subdirectories.

### New function in `core/workspace.py`
Add `initialize_workspace_dirs(workspace: str)`. It creates four subdirectories inside the workspace if they don't exist: `meta/tests`, `meta/test_results`, `meta/reports`, `meta/jsons`.

### Call site
In `core/graph.py`, inside `manager_plan_node`, call `initialize_workspace_dirs` immediately after `firm_memory.init()`.

### Path redirection in `agents/worker.py`
Add a private helper `_redirect_meta_path(rel_path)` to the `write_file` tool handler. Logic: if the path has no parent directory component (i.e., it's a bare filename in the workspace root), check whether it matches one of these patterns and redirect accordingly:
- Test scripts (`test_*.py`, `*_test.py`) → `meta/tests/`
- Test result files (`*_results.md`, `*_report.md`, `test_output*.md`) → `meta/test_results/`
- Gate and phase reports (`gate_report*`, `phase_report*`, `summary*.md`) → `meta/reports/`
- Structured JSON outputs (`gate_feedback.json`, `plan.json`, `*_state.json`, `*feedback*.json`) → `meta/jsons/`

If the path already has a subdirectory component, leave it untouched. Apply this same redirect anywhere in `core/graph.py` that writes `gate_feedback.json` or similar to the workspace root directly.

### Update `workspace.scan()`
After the main file listing, append a `## meta/ (metadata)` section listing up to 20 files found inside `meta/` subdirectories, so the Manager has visibility into test outputs and reports.

---

## Workstream 2 — Memory System Additions

### 2A — New `FirmState` fields
Add to `FirmState` TypedDict in `core/graph.py`:
- `grand_plan: str` — content of `grand_plan.md`; empty string if not yet written
- `git_status: dict` — keys: `initialized` (bool), `remote` (str or None), `branch` (str or None)
- `git_remote_pending: bool` — True when user has been alerted but not yet provided a URL
- `phase_just_completed: bool` — set by `advance_phase_node`; cleared by `phase_summarize_node`
- `phase_outcome: str` — `"SUCCESS"` or `"FAILURE"`
- `phase_failure_cause: str` — populated by `gate_node` when outcome is FAILED
- `phase_failure_resolution: str` — populated by Manager after a phase recovery
- `force_escalation: bool` — set by deadloop detection; signals super-manager should be called

Initialize all new fields with empty/false defaults in the graph's `initial_state`.

### 2B — Grand Plan in `core/firm_memory.py`
Add three functions. Grand plan lives in `<workspace>/.aifirm/grand_plan.md` (task-level, not global):

**`write_grand_plan(session_id, task, phases_overview, risks, done_criteria, model_name)`**
Writes `grand_plan.md` with sections: Mission, Strategic Phases Overview, Key Risks and Mitigations, Definition of Done, and an empty Escalation Log. Includes a creation timestamp, last-modified timestamp, and modification count (starts at 0). Call ONLY when the chief model (`CHIEF_MODEL_NAME` constant) is active.

**`read_grand_plan()`**
Reads and returns `grand_plan.md` content; returns empty string if file doesn't exist.

**`append_grand_plan_escalation(reason, decision, model_name)`**
Appends an entry to the Escalation Log, increments the modification count, and updates the last-modified timestamp. Call ONLY when the chief model is active.

**Integration in `core/graph.py` `manager_plan_node`:**
- If current model equals `CHIEF_MODEL_NAME`: call `write_grand_plan` after plan generation
- Otherwise: call `read_grand_plan()` and store result in `state["grand_plan"]`
- On all subsequent Manager calls (replan, review, refocus): inject `state["grand_plan"]` into the system prompt as a read-only context block

**In `core/models.py`:** Add a `CHIEF_MODEL_NAME` constant. Set it to the T1 (largest) model name detected at startup — the same model already assigned to the Manager/Recruiter/Product Champion tier.

### 2C — Restructure `write_task_memory()` in `core/firm_memory.py`
Replace the function body only (keep the same signature). The new structure adds four new sections while preserving all existing ones:

Section order:
1. `## Task Snapshot` — goal, status, outcome-so-far (existing content, keep as-is)
2. `## Live User Directives` — new; subtitle: *"User thoughts injected during execution. Manager reads at each trigger."*; starts empty
3. `## Key Decisions Made` — existing
4. `## Phase History` — new; subtitle: *"Summarizer appends after each phase"*; starts empty
5. `## Active Constraints` — existing
6. `## Unresolved Questions` — existing
7. `## Failure Log` — new; subtitle: *"Summarizer appends on failure"*; starts empty

Also add these four new functions to `core/firm_memory.py`:

**`inject_user_directive(text)`**
Appends a timestamped `[PENDING]` bullet under `## Live User Directives`. Called from the GUI send handler during BUILD mode. Uses file read-modify-write; inserts after the section header.

**`load_pending_directives()`**
Reads `task_memory.md`, finds all `[PENDING]` entries under Live User Directives, returns them formatted as a string block for Manager prompt injection. Does NOT modify the file.

**`mark_directives_processed()`**
Replaces all `[PENDING]` tags with `[PROCESSED: <timestamp>]` in `task_memory.md`. Called after each Manager LLM response returns.

**`append_phase_history(phase_num, phase_name, outcome, what_was_done, gate_verdict, failure_cause, resolution, good_practice)`**
Appends a structured block under `## Phase History`. For FAILURE: includes root cause and resolution. For SUCCESS: includes good practice if any. Uses file read-modify-write.

**`append_failure_log(phase_num, cause, last_gate_feedback)`**
Appends a structured block under `## Failure Log`. Includes phase number, cause, and a truncated copy of the last gate feedback (cap at 400 chars).

### 2D — History Trend in `core/firm_memory.py`
Add `history_trend.md` to `_firm_defaults()` (global `~/.aifirm/`, alongside `firm_memory.md`). Initialize with a markdown table header with columns: Timestamp, Task, Phase, Event Type, Description, Resolution.

Add two functions:

**`append_history_trend(task, phase, event_type, description, resolution)`**
Appends one row to `~/.aifirm/history_trend.md`. Valid event types: `PHASE_SUCCESS`, `PHASE_FAILURE`, `GATE_LOOP`, `TASK_COMPLETE`, `TASK_FAILED`, `DEADLOOP_DETECTED`, `ESCALATION`. Sanitize pipe characters in all values before writing.

**`check_deadloop(task, phase, event_type, threshold=3)`**
Reads `history_trend.md` and counts rows matching all three of task (first 20 chars), phase, and event_type. Returns True if count >= threshold.

**`read_history_trend(n=20)`**
Returns the last n data rows of `history_trend.md` as a markdown string, including the header rows.

**Integration:** Inject `read_history_trend(20)` into the Manager's initial planning context alongside `read_firm_memory()`.

---

## Workstream 3 — Summarizer Upgrade

### 3A — New `phase_summarize_node` in `core/graph.py`
This is a **zero-LLM node** — pure data harvest from existing state fields. No model call.

What it does:
1. Reads `current_phase`, `phase_outcome`, `phase_failure_cause`, `phase_failure_resolution`, `revision_count`, `gate_decision`, `phase_worker_results` from state
2. Derives `phase_name` by parsing `#### Phase N: <name>` from the plan string using regex
3. Derives `what_was_done` from the titles in `phase_worker_results` (max 3 workers)
4. Derives `good_practice` string: `"Phase passed gate on first attempt"` if `revision_count == 0` and SUCCESS; `"Recovered after N gate revision(s)"` otherwise
5. Calls `firm_memory.append_phase_history(...)` with all derived values
6. Calls `firm_memory.append_history_trend(...)` with `PHASE_SUCCESS` or `PHASE_FAILURE`
7. Calls `firm_memory.check_deadloop(...)` for `PHASE_FAILURE`; if True, calls `append_history_trend` with `DEADLOOP_DETECTED` and sets `state["force_escalation"] = True`
8. Calls `firm_memory.append_firm_memory(...)` with a lightweight phase-level entry (task title suffixed with `[Phase N]`, single learning = failure cause or good practice)
9. Clears `state["phase_just_completed"]` to False

**Wire into graph:**
- After `advance_phase_node` → `phase_summarize_node` → `drift_detector_node` (replaces current direct edge)
- Before final `summarize_node` when a phase fails terminally (revision cap hit): route through `phase_summarize_node` first

### 3B — Update `prompts/summarizer.md`
Add a section titled `## Output Requirements` with explicit rules:
- For FAILURE: describe the specific technical cause (not a category label like "LOGIC error"). Name the exact function, file, and error. Describe the exact fix applied.
- For SUCCESS: name one concrete technique used (not "code was correct"). Be specific about what was done and why it was the right choice.
- Provide examples of wrong vs. right phrasing for both cases.

### 3C — `write_failure_report()` function
Add to `agents/summarizer.py` (or `core/graph.py` if cleaner). Call at end-of-run when outcome is FAILURE.

What it produces: a markdown file at `<workspace>/meta/reports/FAILURE_REPORT_<timestamp>.md`.

Contents:
- Task name, phase that failed, timestamp
- **What Was Attempted**: extracted `## Phase History` section from `task_memory.md`
- **Final Failure**: phase number, root cause, number of gate revisions attempted, full last gate feedback (cap at 1200 chars)
- **Suggested Next Steps**: instruction to restart and address the root cause

After writing the report, also call `firm_memory.append_failure_log(...)` and `firm_memory.append_history_trend(...)` with `TASK_FAILED`.

Also call `write_failure_report(state)` from `summarize_node` when the run outcome is FAILURE.

---

## Workstream 4 — Interactive Dialogue During BUILD

### 4A — Keep input bar enabled in `core/gui.py`
Find where the input bar and send button are disabled when BUILD starts. Replace that block:
- Add an instance flag `self._build_mode = False` initialized in `__init__`
- On BUILD start: set `self._build_mode = True`, keep input bar and send button **enabled**, change placeholder text to `"💬 Inject directive — Manager picks it up at next cycle"`
- On BUILD finish (inside `show_task_complete()` or equivalent): set `self._build_mode = False`, restore original placeholder text

### 4B — Modify the send handler in `core/gui.py`
At the top of `_on_send()` (or equivalent), before the existing queue-put logic, add a branch:
- If `self._build_mode` is True: call `firm_memory.inject_user_directive(text)`, show a brief acknowledgment message (`"✅ Directive noted — Manager picks it up at next cycle"`), clear the input bar, and return early — do NOT put the text into the input queue
- If `self._build_mode` is False: existing behaviour unchanged

For the acknowledgment display: use whichever mechanism is simplest in the existing GUI (status bar update, or a dimmed italic line in the Manager panel).

### 4C — Manager consumes directives in `agents/manager.py`
In `plan()`, `replan()`, and `review()`:
- Before assembling the final `firm_context` string: call `firm_memory.load_pending_directives()`
- If the result is non-empty: prepend it to `firm_context`, separated by a horizontal rule
- After the LLM response is received and parsed: call `firm_memory.mark_directives_processed()`

This guarantees any directive injected while workers are running is consumed at the very next Manager invocation without disturbing any in-flight worker.

---

## Workstream 5 — Git Support

### 5A — New file `core/git_manager.py`
Create with five functions. All use `subprocess` with `cwd=workspace`. All are synchronous.

**`check_status(workspace) → dict`**
Runs `git rev-parse --is-inside-work-tree`. If it fails: returns `{initialized: False, remote: None, branch: None}`. If it succeeds: queries `git remote get-url origin` and `git branch --show-current` and returns all three values.

**`ensure_gitignore(workspace)`**
Appends missing entries to `.gitignore` (creating it if absent): `.aifirm/knowledge/chroma/`, `.aifirm/knowledge/*.db`, `.aifirm/logs/`, `__pycache__/`, `*.pyc`, `.env`. Only appends entries not already present.

**`setup_remote(workspace, remote_url) → tuple[bool, str]`**
Calls `ensure_gitignore`. Inits repo if not initialized. Adds or updates `origin` remote. If no commits exist yet: stages all files and makes an initial commit with message `"chore: initial firm setup — project onboarded"`. Pushes to `origin HEAD`. Returns `(True, success_message)` or `(False, error_message)`.

**`commit_phase(workspace, phase_num, phase_name, summary, task_slug) → tuple[bool, str]`**
Stages all changes (`git add -A`). Checks if anything is staged; if nothing, returns early with `(False, "Nothing to commit")`. Commits with a Conventional Commits message: prefix `feat(phase-N):`, subject is `phase_name`, body includes summary and two trailer lines `AI-Firm-Phase: N` and `AI-Firm-Task: task_slug`. If a remote is configured, pushes and returns the result. Returns `(True, message)` or `(False, error)`.

**`commit_task_end(workspace, task_slug, success)`**
Stages all, skips if nothing staged. Commits with prefix `chore(task-done):` on success or `fix(task-failed):` on failure, subject is `task_slug`. Pushes if remote is configured. No return value.

**`get_short_hash(workspace) → str`**
Runs `git rev-parse --short HEAD`. Returns the hash or empty string on failure.

### 5B — Git check in `manager_plan_node` (`core/graph.py`)
After `initialize_workspace_dirs`, call `git_manager.check_status(state["workspace"])`. Store result in `state["git_status"]`. If not initialized or no remote: set `state["git_remote_pending"] = True` and call `ui.show_git_alert(message)` with an explanatory message. The firm continues working — this is non-blocking.

### 5C — Git alert widget in `core/gui.py`
Add `show_git_alert(message)` and `hide_git_alert()` to `FirmDisplay`. Implement as a persistent, dismissible banner inserted above the main panel layout. The banner contains: the alert message, a `QLineEdit` for the GitHub URL, and a `"Connect"` button.

On "Connect" click: call `git_manager.setup_remote(workspace, url)`. On success: call `hide_git_alert()` and show a success status message. On failure: show the error message inline in the banner.

Add a `set_workspace(path)` setter to `FirmDisplay`. Call `ui.set_workspace(state["workspace"])` in `manager_plan_node` so the banner can access the workspace path for the connect call.

The banner must not block, interrupt, or visually interfere with any running BUILD.

### 5D — Phase commit in `advance_phase_node` (`core/graph.py`)
At the end of `advance_phase_node`, after the phase counter is incremented:
- Derive `completed_phase` (current_phase minus one)
- Extract the phase name from the plan using the same regex helper used in `phase_summarize_node`
- Call `git_manager.commit_phase(...)` with the workspace, phase number, phase name, a short summary string, and the task slug from `firm_memory._task_slug(state["task"])`
- Show the result message via `ui.show_status(msg)` — a brief, non-intrusive status update

### 5E — Final commit in `summarize_node` (`core/graph.py`)
At the very end of `summarize_node`, after all firm memory harvest is complete:
Call `git_manager.commit_task_end(workspace, task_slug, success=state["gate_decision"] != "FAILED")`.

---

## Workstream 6 — Obsidian + ChromaDB Knowledge Base

### 6A — Dependencies
Add to `requirements.txt`: `chromadb>=0.4.0` and `sentence-transformers>=2.2.0`.

### 6B — New file `core/knowledge.py`
Implement a `KnowledgeBase` class and a module-level `kb()` singleton accessor.

**Storage locations** (both under `~/.aifirm/knowledge/` — firm-level, global):
- ChromaDB: `~/.aifirm/knowledge/chroma/` (persistent client)
- Obsidian vault: `~/.aifirm/knowledge/vault/`

**Vault folder structure** created on init: `Inbox/`, `Facts/`, `Patterns/`, `Tasks/`, `Firm/`, `Templates/`. Write two Obsidian template files into `Templates/` on first init: `fact_template.md` and `pattern_template.md` with appropriate YAML frontmatter fields.

**Embedding model:** `all-MiniLM-L6-v2` from `sentence-transformers` — small (~80MB), fully local.

**ChromaDB collections:** `facts` and `patterns`.

**`add_fact(content, source, tags, task="")`**
Generates an embedding, adds to `facts` collection with metadata (source, tags as JSON string, task, date). Also writes an Obsidian markdown note to `vault/Facts/` with YAML frontmatter containing all metadata fields.

**`add_pattern(content, pattern_type, tags, outcome="SUCCESS")`**
Same structure but writes to `patterns` collection and `vault/Patterns/`. `pattern_type` values: `CODING`, `PLANNING`, `UI`, `ENVIRONMENT`, `FAILURE_RECOVERY`.

**`query(query_text, collection="all", n_results=5, tag_filter=None) → list[dict]`**
Encodes query, searches one or both collections, applies tag_filter post-query (since ChromaDB doesn't natively filter JSON arrays), merges results, sorts by distance, returns top n_results. Each result dict contains: `content`, `metadata`, `collection`, `distance`.

**`format_for_prompt(query_text, tags, max_tokens=800) → str`**
Calls `query(n_results=8, tag_filter=tags)`. Returns a formatted markdown string starting with `## Relevant Firm Knowledge (from past runs)`, one bullet per result with a type emoji prefix. Truncates to `max_tokens * 4` characters at the last newline boundary, appending `[...truncated for context budget]` if cut. Returns empty string if no results.

### 6C — Wire KB into the firm

**`manager_plan_node` in `core/graph.py`:**
After assembling `firm_context` (from `read_firm_memory`, `read_history_trend`, etc.), call `kb().format_for_prompt(state["task"], tags, max_tokens=800)`. If non-empty, append to `firm_context` separated by a blank line. The `firm_context` string already flows into `manager.plan()` — no signature change needed in `agents/manager.py`.

**`agents/researcher.py`:**
After each successful URL fetch and summary extraction, call `kb().add_fact(summary, url, tags, task)`. Tags come from `firm_memory._extract_tags(state["task"])`.

**`agents/summarizer.py` end-of-run harvest:**
After the existing `append_firm_memory` call, parse the `## Phase History` section of `task_memory.md` using regex. For each phase block:
- If FAILURE and root cause + resolution are present: call `kb().add_pattern(...)` with `pattern_type="FAILURE_RECOVERY"` and `outcome="FAILURE"`
- If SUCCESS and a good practice is present: call `kb().add_pattern(...)` with `pattern_type="CODING"` and `outcome="SUCCESS"`

### 6D — Obsidian vault setup note
Update `README.md` under a new `## Memory & Knowledge` section: state that the Obsidian vault is at `~/.aifirm/knowledge/vault/` and should be opened as a vault in Obsidian. The ChromaDB index is at `~/.aifirm/knowledge/chroma/` and is excluded from git via `.gitignore`.

---

## Integration Checklist

After all workstreams are implemented, verify:

- [ ] `meta/tests/`, `meta/test_results/`, `meta/reports/`, `meta/jsons/` are created before any agent runs
- [ ] After a complete BUILD run: workspace root contains no `.json`, `test_*.py`, or `*_report.md` files
- [ ] `task_memory.md` contains all seven sections including `## Live User Directives`, `## Phase History`, and `## Failure Log`
- [ ] Typing in the input bar during BUILD calls `inject_user_directive()` and does NOT enter the task queue
- [ ] After each Manager invocation: `[PENDING]` tags become `[PROCESSED: ts]`
- [ ] `phase_summarize_node` fires after every phase transition (both success and failure)
- [ ] A deadloop (3+ failures on same phase) sets `force_escalation = True` and writes `DEADLOOP_DETECTED` to history_trend
- [ ] After each successful phase: git commit fires; push fires if remote is configured
- [ ] Git alert banner appears (non-blocking) when no remote is configured
- [ ] Git banner disappears on successful remote connect
- [ ] Failed task produces `meta/reports/FAILURE_REPORT_<timestamp>.md`
- [ ] `~/.aifirm/history_trend.md` has rows for every phase and every task-end event
- [ ] `grand_plan.md` is written only when `CHIEF_MODEL_NAME` is active; all other Manager calls only read it
- [ ] After a research-heavy BUILD: ChromaDB `facts` collection is non-empty
- [ ] After any BUILD with gate revisions: ChromaDB `patterns` collection has `FAILURE_RECOVERY` entries
- [ ] Obsidian vault at `~/.aifirm/knowledge/vault/` has populated `Facts/` and `Patterns/` subdirectories
- [ ] Manager KB injection is capped at 800 tokens and does not appear when KB is empty