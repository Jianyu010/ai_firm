# MnemonicOS Cleanup Roadmap

## Summary

MnemonicOS integration in AI Firm is already live. This roadmap is a cleanup-and-hardening pass, not a new integration build. Local AI Firm memory remains authoritative, MnemonicOS stays an optional external shared-memory layer, and no backfill of existing local memory will be added.

## Workstreams

### 1. Align The Source Of Truth

- Replace `development/mnemonicos_integration.md` with a current design note.
- Document the live architecture only:
  local `.aifirm/` and `database/` memory stay authoritative, MnemonicOS is optional and external, retrieval is local-first with MnemonicOS appended as broader context, and degradation is graceful.
- Document one-time external setup:
  `AGENTS.md` registration and `MNEMONICOS_ROOT` override.

### 2. Remove Redundant External Writes

- Remove MnemonicOS ingestion from `append_board_row()` in `core/firm_memory.py`.
- Keep local `success_board.md` and `failure_board.md` behavior unchanged.
- Keep `append_firm_memory()` as the single outcome-level MnemonicOS sync path.

### 3. Harden Session Identity

- Add a timestamp suffix (`YYYYMMDD-HHMM`) to active MnemonicOS slug generation in `core/firm_memory.py`.
- Apply it to firm-memory, tool-experience, and pattern ingestion paths.
- Do not add backfill or migration logic.

### 4. Remove Dead Compatibility Code

- Delete `format_tool_event_as_session()` from `core/mnemonic_bridge.py`.
- Remove its backward-compatibility note.
- Keep the bridge surface limited to:
  `is_mnemonic_os_available()`, `query_mnemonic_os()`, and `ingest_mnemonic_session()`.

### 5. Verify End-To-End Behavior

- Verify local-only behavior with MnemonicOS absent.
- Verify external sync with MnemonicOS configured.
- Confirm retrieval remains local-first and MnemonicOS stays appended as broader context.
- Confirm repeated same-domain runs produce distinct MnemonicOS session slugs.

## Behavioral Notes

- No backfill of existing `database/` memory will be added.
- Tool-experience sync remains distilled, but it is not strictly end-of-run only under the current implementation.
- Removing board-row MnemonicOS sync is intended to reduce duplicate outcome-level external memory, while leaving local board files intact.

## Files In Scope

- `development/mnemonicos_integration.md`
- `core/firm_memory.py`
- `core/mnemonic_bridge.py`

## Test Scenarios

1. The replacement MnemonicOS note contains no stale “scaffolded” or “unwired” language.
2. `format_tool_event_as_session` has no remaining references after cleanup.
3. Repeated runs produce distinct `ai_firm-tool-exp-*` or `ai_firm-firm-mem-*` session names.
4. One completed task produces one outcome-level MnemonicOS entry rather than firm-memory plus board-row duplicates.
5. Renaming MnemonicOS config does not break AI Firm execution.
6. Later related runs still show `[MnemonicOS/...]` context appended after local memory results.

## Assumptions

- The `mnemonicos-bridge` skill is not available in this session, so this roadmap is based on direct repo inspection.
- “Restart fresh” applies only to MnemonicOS history; existing AI Firm local memory remains intact and local-first.
- Changing tool-experience sync to final-run-only is out of scope for this roadmap.
