# Runtime Refinement Plan

## Goals

This change set tightens three weak areas in the current AI Firm runtime:

1. Memory capture is too sparse and too generic to be useful.
2. Trivial mutating tasks are forced through the heavyweight BUILD pipeline.
3. Gate and chamber loops can spin too long before the system changes strategy.

## Scope

### 1. Memory and Knowledge Base

- Add a dedicated helper for appending entries under `## Key Decisions Made` in task memory.
- Record planning and execution decisions at the points where the graph already has high-signal state:
  - initial plan creation
  - chamber refinement
  - gate failures
  - summon resolutions
- Make phase success notes specific enough to become reusable patterns.
- Expand researcher persistence so the KB stores more than a tiny snippet from one URL.
- Surface KB readiness in the startup log so degraded mode is visible.

### 2. QUICK Tier

- Extend routing from `DIRECT | CONSULT | BUILD` to `DIRECT | CONSULT | QUICK | BUILD`.
- Add a `quick_action_node` for one-shot operational tasks.
- Add a `quick_verify_node` that verifies artifacts without replaying side effects.
- Keep QUICK runs in the memory/archive flow so the firm still learns from them.

### 3. Gate Loop Control

- Add pressure-aware review behavior to the Manager gate review.
- Lower `REVISION_CAP` to a practical circuit breaker.
- Route chamber vetoes through manager revision instead of straight back to recruitment.
- Preserve correctness by forcing a terminal gate choice at high revision counts:
  - non-final phase: `PHASE_COMPLETE` or `FAILED`
  - final phase: `APPROVED` or `FAILED`

## Planned File Changes

### `core/firm_memory.py`

- Add `append_key_decision(source, text)`.
- Keep all task-memory mutations centralized here instead of doing raw string replacement inside graph nodes.

### `agents/researcher.py`

- Save a larger fact payload.
- Save a planning pattern from the research report.
- Log KB persistence success/failure.

### `agents/router.py`

- Add the `QUICK` class and examples.

### `agents/manager.py`

- Extend `review()` with `revision_count`.
- Add pressure text that relaxes revision behavior after repeated loops.
- At high revision counts, disallow another `NEEDS_REVISION`.

### `core/graph.py`

- Record key decisions after plan creation, chamber refinement, gate failures, and summon resolution.
- Add `quick_action_node` and `quick_verify_node`.
- Wire QUICK routing into the graph.
- Pass `revision_count` into `manager.review()`.
- Lower `REVISION_CAP`.
- Route chamber vetoes through `manager_plan_revision`.
- Improve `phase_summarize_node` good-practice content.

### `main.py`

- Log knowledge-base readiness after model initialization.
- Treat QUICK runs like BUILD for the completion banner.

## Verification Plan

- Run `python -m py_compile` over the modified Python files.
- Sanity-check the new graph wiring by importing `core.graph`.
- Inspect the generated plan file and confirm the new helpers are referenced from graph nodes.

## Notes

- QUICK verification must remain signal-only:
  - file existence checks
  - Python syntax checks only
  - one lightweight LLM consistency pass
- QUICK verification must not re-run mutating scripts.
- The memory changes are intentionally modest: they improve the existing structure rather than replacing it with a new subsystem.
