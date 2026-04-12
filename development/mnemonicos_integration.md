# MnemonicOS Integration Plan

## Context

AI Firm writes to five long-term memory stores in `database/`: `firm_memory.md` (cross-run
outcomes & learnings), `tool_memory.md` (distilled tool experiences), `pattern_library.md`
(reusable patterns), `success_board.md`, and `failure_board.md`. A bridge module
(`core/mnemonic_bridge.py`) was scaffolded to connect to MnemonicOS (`~/ai_memory`), a
centralized vault any AI on the machine can query. The bridge has 3 bugs and nothing is wired.

**Goal:** fix the bridge, hook all four write functions into MnemonicOS as push, wire
MnemonicOS pull into retrieval and planning, register AI Firm as an agent, and degrade
gracefully when MnemonicOS is absent.

**Excluded from sync:** `hardware_survey.json`, `history_trend.md` (ephemeral/debugging),
`tool_usage_log.jsonl` (raw telemetry — distilled form already captured by tool_memory).

---

## Memory Type Mapping

| Firm store | Write function | MnemonicOS note type |
|---|---|---|
| `firm_memory.md` | `append_firm_memory` | `concept` (success) / `incident` (failure) |
| `tool_memory.md` | `append_tool_experience` | `procedure` (success) / `incident` (failure) |
| `pattern_library.md` | `append_pattern` | `procedure` |
| `success_board.md` | `append_board_row(board="success")` | `decision` |
| `failure_board.md` | `append_board_row(board="failure")` | `incident` |

---

## Step 1 — Fix `core/mnemonic_bridge.py`

### Bug 1 — Wrong `--config` placement (line 23)

CLI parses `--config` before the subcommand. Current: `second_brain retrieve --config <path>`.
Correct: `second_brain --config <path> retrieve`.

Replace `_build_mnemonicos_args`:

```python
def _build_mnemonicos_args(command: str, extra: list[str] | None = None) -> list[str]:
    args = ["-m", "second_brain", "--config", str(MNEMONICOS_CONFIG), command]
    if extra:
        args.extend(extra)
    return args
```

### Bug 2 — Missing PYTHONPATH (line 18)

`python3 -m second_brain` fails because `~/ai_memory/src` is not in `PYTHONPATH`.

Add `import sys` at top. Replace `_find_mnemonicos_python`, add `_build_env`, update
`_run_mnemonicos` to pass `env=_build_env()` and remove `input=...`:

```python
def _find_mnemonicos_python() -> str | None:
    if (MNEMONICOS_ROOT / "src" / "second_brain").exists():
        return sys.executable
    return None

def _build_env() -> dict:
    env = dict(os.environ)
    src_path = str(MNEMONICOS_ROOT / "src")
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_path}:{existing}" if existing else src_path
    return env
```

### Bug 3 — stdin vs `--content` flag (line 76)

`ingest-session` CLI expects `--content STR`, not stdin.

Replace `ingest_mnemonic_session`:

```python
def ingest_mnemonic_session(
    agent: str, slug: str, content: str,
    tags: list[str] | None = None,
    source_refs: list[str] | None = None,
) -> bool:
    args = ["--agent", agent, "--slug", slug, "--content", content]
    if tags:
        for tag in tags:
            args.extend(["--tag", tag])
    if source_refs:
        for ref in source_refs:
            args.extend(["--source-ref", ref])
    return bool(_run_mnemonicos("ingest-session", args))
```

### Fix `query_mnemonic_os` — return `list[dict]` not `str`

```python
def query_mnemonic_os(
    query: str, top_k: int = 3, query_type_hint: str | None = None
) -> list[dict]:
    args = [query, "--json", "--top-k", str(top_k)]
    if query_type_hint:
        args.extend(["--query-type-hint", query_type_hint])
    raw = _run_mnemonicos("retrieve", args)
    if not raw:
        return []
    try:
        return json.loads(raw).get("hits", [])
    except Exception:
        return []
```

### Update `MNEMONICOS_CONFIG` to prefer `memory.toml`

```python
_CONFIG_CANDIDATES = [
    MNEMONICOS_ROOT / "config" / "memory.toml",
    MNEMONICOS_ROOT / "config" / "memory.example.toml",
]
MNEMONICOS_CONFIG = next((p for p in _CONFIG_CANDIDATES if p.exists()), _CONFIG_CANDIDATES[-1])
```

### Add 4 format functions (new)

**`format_experience_as_session(exp: dict) -> str`** — tool experience → `procedure` or `incident`:

```python
def format_experience_as_session(exp: dict[str, Any]) -> str:
    import yaml
    tool = exp.get("tool", "tool")
    nuance = exp.get("nuance", "")
    next_time = exp.get("next_time_guidance", "")
    what_not = exp.get("what_not_to_do", "")
    tags = exp.get("tags", [])
    is_failure = "fail" in nuance.lower() or "error" in nuance.lower()
    if is_failure:
        marker = {
            "type": "incident",
            "title": f"Tool failure: {tool} — {nuance[:80]}",
            "cause": exp.get("what_happened", "")[:200],
            "fix": next_time,
            "confidence": "high",
            "tags": tags + ["tool-failure"],
        }
    else:
        steps = [s for s in [next_time, f"Avoid: {what_not}" if what_not else ""] if s]
        marker = {
            "type": "procedure",
            "title": f"Use {tool}: {nuance[:80]}",
            "steps": steps or [next_time],
            "confidence": "high",
            "tags": tags + ["tool-usage"],
        }
    return (
        f"# AI Firm tool experience: {tool}\n\n"
        f"Nuance: {nuance}\nNext: {next_time}\n\n"
        f"```memory\n{yaml.dump({'items': [marker]}, sort_keys=False)}```\n"
    )
```

**`format_firm_memory_as_session(task_title, outcome, learnings, tags) -> str`** — cross-run outcome → `concept` (success) or `incident` (failure):

```python
def format_firm_memory_as_session(
    task_title: str, outcome: str, learnings: list[str], tags: list[str]
) -> str:
    import yaml
    is_failure = "fail" in outcome.lower() or "reject" in outcome.lower()
    body = " ".join(learnings)
    if is_failure:
        marker = {
            "type": "incident",
            "title": f"Task outcome: {task_title[:80]}",
            "symptom": outcome,
            "fix": body[:300],
            "confidence": "medium",
            "tags": tags + ["firm-memory", "failure"],
        }
    else:
        marker = {
            "type": "concept",
            "title": f"Task outcome: {task_title[:80]}",
            "body": f"{outcome}. {body[:300]}",
            "confidence": "medium",
            "tags": tags + ["firm-memory", "success"],
        }
    bullets = "\n".join(f"- {l}" for l in learnings)
    return (
        f"# AI Firm task outcome: {task_title}\n\n"
        f"Outcome: {outcome}\nLearnings:\n{bullets}\n\n"
        f"```memory\n{yaml.dump({'items': [marker]}, sort_keys=False)}```\n"
    )
```

**`format_pattern_as_session(section, pattern) -> str`** — pattern library entry → `procedure`:

```python
def format_pattern_as_session(section: str, pattern: str) -> str:
    import yaml
    marker = {
        "type": "procedure",
        "title": f"Pattern [{section}]: {pattern[:80]}",
        "steps": [pattern],
        "confidence": "high",
        "tags": ["pattern-library", section.lower().replace(" ", "-")],
    }
    return (
        f"# AI Firm pattern: {section}\n\n{pattern}\n\n"
        f"```memory\n{yaml.dump({'items': [marker]}, sort_keys=False)}```\n"
    )
```

**`format_board_row_as_session(board, task, phase, what, recovery, tags_str) -> str`** — board row → `decision` (success) or `incident` (failure):

```python
def format_board_row_as_session(
    board: str, task: str, phase: str, what: str, recovery: str, tags_str: str
) -> str:
    import yaml
    tags_list = [t.strip() for t in tags_str.split(",") if t.strip()] + [board]
    if board == "failure":
        marker = {
            "type": "incident",
            "title": f"Failure at phase {phase}: {what[:80]}",
            "symptom": what,
            "fix": recovery,
            "confidence": "high",
            "tags": tags_list,
        }
    else:
        marker = {
            "type": "decision",
            "title": f"Success at phase {phase}: {what[:80]}",
            "body": f"{what}. Recovery/notes: {recovery}",
            "confidence": "high",
            "tags": tags_list,
        }
    return (
        f"# AI Firm {board} board: {task}\n\n"
        f"Phase: {phase}\nWhat: {what}\nRecovery: {recovery}\n\n"
        f"```memory\n{yaml.dump({'items': [marker]}, sort_keys=False)}```\n"
    )
```

---

## Step 2 — Hook pushes in `core/firm_memory.py`

Add at top of file (graceful degradation):

```python
try:
    from core import mnemonic_bridge as _mnemo
    _MNEMO_AVAILABLE = True
except ImportError:
    _MNEMO_AVAILABLE = False
```

### After `append_firm_memory()` file write (after line 834)

```python
    if _MNEMO_AVAILABLE:
        try:
            if _mnemo.is_mnemonic_os_available():
                content = _mnemo.format_firm_memory_as_session(
                    task_title, outcome, learnings, tags)
                slug = re.sub(r"[^a-z0-9]+", "-", task_title.lower())[:40].strip("-")
                _mnemo.ingest_mnemonic_session(
                    "ai_firm", f"firm-mem-{slug}", content,
                    tags=tags + ["firm-memory"])
        except Exception:
            pass
```

### After `append_tool_experience()` file write (after line 591)

```python
    if _MNEMO_AVAILABLE:
        try:
            if _mnemo.is_mnemonic_os_available():
                exp = dict(
                    tool=tool, task_context=task_context, phase=phase, why_used=why_used,
                    what_happened=what_happened, nuance=nuance,
                    next_time_guidance=next_time_guidance, what_not_to_do=what_not_to_do,
                    tags=tags)
                content = _mnemo.format_experience_as_session(exp)
                slug = re.sub(r"[^a-z0-9]+", "-", tool.lower())[:40].strip("-")
                _mnemo.ingest_mnemonic_session(
                    "ai_firm", f"tool-exp-{slug}", content,
                    tags=tags + ["tool-memory"])
        except Exception:
            pass
```

### After `append_pattern()` write (after line 863)

```python
    if _MNEMO_AVAILABLE:
        try:
            if _mnemo.is_mnemonic_os_available():
                session_content = _mnemo.format_pattern_as_session(section, pattern)
                slug = re.sub(r"[^a-z0-9]+", "-", section.lower())[:40].strip("-")
                _mnemo.ingest_mnemonic_session(
                    "ai_firm", f"pattern-{slug}", session_content,
                    tags=["pattern-library", section.lower()[:30]])
        except Exception:
            pass
```

### After `append_board_row()` write (after line 884)

```python
    if _MNEMO_AVAILABLE:
        try:
            if _mnemo.is_mnemonic_os_available():
                session_content = _mnemo.format_board_row_as_session(
                    board, task, phase, what, recovery, tags)
                slug = re.sub(r"[^a-z0-9]+", "-", task.lower())[:30].strip("-")
                _mnemo.ingest_mnemonic_session(
                    "ai_firm", f"{board}-{slug}", session_content,
                    tags=[board, "outcome-board"])
        except Exception:
            pass
```

---

## Step 3 — Hook pull in `core/firm_memory.py`

In `read_relevant_tool_experiences()`, after `if not scored: return ""` (line 670),
before `scored.sort(...)` (line 672):

```python
    mnemonic_bullets: list[str] = []
    if _MNEMO_AVAILABLE:
        try:
            if _mnemo.is_mnemonic_os_available():
                hits = _mnemo.query_mnemonic_os(
                    f"{task} {' '.join(tools or [])} {role_hint}".strip(), top_k=3)
                for hit in hits:
                    t = hit.get("type", "")
                    title = hit.get("title", "")
                    excerpt = hit.get("excerpt", hit.get("summary", ""))
                    if title and t in {"procedure", "incident", "source"}:
                        mnemonic_bullets.append(
                            f"- [MnemonicOS/{t}] {title}: {str(excerpt)[:120]}")
        except Exception:
            pass

    if not scored and not mnemonic_bullets:
        return ""
```

Then add before the final `return "\n".join(lines)`:

```python
    lines.extend(mnemonic_bullets)
    return "\n".join(lines)
```

---

## Step 4 — Broader context pull in `core/graph.py`

Add import near top (with other optional imports):

```python
try:
    from core import mnemonic_bridge as _mnemo_bridge
except ImportError:
    _mnemo_bridge = None
```

In `manager_plan_node()`, after line 480 (`firm_context += f"\n{tool_experience}\n"`):

```python
        # Broader MnemonicOS context: decisions, concepts, incidents from all AI agents
        if _mnemo_bridge is not None:
            try:
                if _mnemo_bridge.is_mnemonic_os_available():
                    hits = _mnemo_bridge.query_mnemonic_os(state["task"], top_k=4)
                    if hits:
                        ctx_lines = ["## Broader Context (MnemonicOS)"]
                        for hit in hits:
                            t = hit.get("type", "note")
                            title = hit.get("title", "")
                            excerpt = hit.get("excerpt", hit.get("summary", ""))
                            ctx_lines.append(f"- [{t}] {title}: {str(excerpt)[:160]}")
                        firm_context += "\n" + "\n".join(ctx_lines) + "\n"
            except Exception:
                pass
```

---

## Step 5 — MnemonicOS setup

**Create `~/ai_memory/config/memory.toml`**: copy `memory.example.toml` contents, then append:

```toml
[agents.ai_firm]
session_prefix = "ai_firm"
can_promote = true
```

**Edit `~/ai_memory/brain/system/AGENTS.md`**: add after the `claude:` block:

```yaml
  ai_firm:
    scope:
      - raw/sessions
      - wiki/procedures
      - wiki/incidents
      - wiki/sources
      - wiki/concepts
      - wiki/decisions
      - wiki/review
    can_promote: true
    can_write_canonical: true
    session_prefix: ai_firm
```

---

## Graceful Degradation

All calls gated by:
1. `_MNEMO_AVAILABLE` — import-time check, no subprocess
2. `is_mnemonic_os_available()` — filesystem check: `~/ai_memory/src/second_brain` exists + config exists
3. Every call wrapped in `try/except Exception: pass`

AI Firm works normally when MnemonicOS is absent — no exceptions propagate.

---

## Verification

1. **Bridge smoke test** (Python REPL from `AI_firm/`):

   ```python
   from core.mnemonic_bridge import is_mnemonic_os_available, query_mnemonic_os, ingest_mnemonic_session
   print(is_mnemonic_os_available())   # True
   ok = ingest_mnemonic_session("ai_firm", "test-slug", "# test\nsome content")
   print(ok)                           # True
   hits = query_mnemonic_os("python file editing")
   print(hits)                         # list of dicts
   ```

2. **Push path**: Run a minimal AI Firm task. After run, check:
   - `~/ai_memory/brain/raw/sessions/` for files prefixed `ai_firm`
   - `~/ai_memory/brain/wiki/procedures/`, `wiki/incidents/`, `wiki/concepts/` for promoted notes

3. **Pull path**: Run a second task of same type — verify `read_relevant_tool_experiences`
   returns `[MnemonicOS/...]` bullets.

4. **Planning context**: Temporarily log `firm_context` in `manager_plan_node` — verify it
   contains `## Broader Context (MnemonicOS)` after vault has entries.

5. **Degradation test**: Rename `memory.toml` to `memory.toml.bak` — AI Firm must complete
   with no exceptions, `is_mnemonic_os_available()` returns `False`.
