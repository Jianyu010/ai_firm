# MnemonicOS Integration Design Note

## Status

MnemonicOS integration is live in AI Firm as of this cleanup pass. Local AI Firm memory remains authoritative, and MnemonicOS acts as an optional external shared-memory layer on top of it.

## Architecture

- Local `.aifirm/` task memory and `database/` firm memory remain the system of record.
- MnemonicOS is queried after local memory and appended as broader external context.
- MnemonicOS writes are best-effort and degrade gracefully when the external vault is unavailable.
- No backfill is performed for existing local memory. MnemonicOS history for AI Firm starts from the first run after registration.

## Retrieval Order

1. Local task memory in `.aifirm/`
2. Local firm memory in `database/`
3. MnemonicOS results appended as broader context

Current pull points:

- `core/firm_memory.py::read_relevant_tool_experiences()` appends `[MnemonicOS/<type>]` bullets after local scoring.
- `core/graph.py::manager_plan_node()` appends `## Broader Context (MnemonicOS)` to planning context.
- `core/graph.py` worker recruitment/execution flow can attach role-specific MnemonicOS context when available.

## Sync Scope

Pushed to MnemonicOS:

- `firm_memory.md` as `concept` or `incident`
- distilled tool experiences as `procedure` or `incident`
- `pattern_library.md` entries as `procedure`

Not pushed to MnemonicOS:

- `history_trend.md`
- `.aifirm/tool_usage_log.jsonl`
- `hardware_survey.json`
- `.aifirm/` task files
- outcome board rows in `success_board.md` and `failure_board.md`

## Stable Integration Surface

The rest of the app should interact with MnemonicOS only through these bridge functions in `core/mnemonic_bridge.py`:

- `is_mnemonic_os_available() -> bool`
- `query_mnemonic_os(query, top_k, query_type_hint) -> list[dict]`
- `ingest_mnemonic_session(agent, slug, content, tags, source_refs) -> bool`

## External Setup

One-time setup in the external MnemonicOS vault:

1. Copy `~/ai_memory/config/memory.example.toml` to `~/ai_memory/config/memory.toml` if needed.
2. Register AI Firm in `~/ai_memory/brain/system/AGENTS.md`:

```yaml
ai_firm:
  scope: [raw/sessions, wiki/procedures, wiki/incidents, wiki/sources, wiki/concepts, wiki/decisions, wiki/review]
  can_promote: true
  can_write_canonical: true
  session_prefix: ai_firm
```

3. Set `MNEMONICOS_ROOT` if the vault is not located at `~/ai_memory`.

## Verification

Use this smoke-check sequence after changes:

1. Verify the bridge reports available only when the MnemonicOS source tree and config exist.
2. Verify a new AI Firm run ingests new firm memory, tool experience, or pattern entries into MnemonicOS.
3. Verify a later related run surfaces `[MnemonicOS/...]` context after local memory results.
4. Verify planning context includes `## Broader Context (MnemonicOS)` when the external vault contains matching entries.
5. Verify AI Firm still completes tasks normally when MnemonicOS config is absent or renamed.
