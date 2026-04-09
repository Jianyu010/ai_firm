"""
Dynamic model catalog and role assignment.

On startup the hardware survey discovers installed Ollama models and their RAM
footprint.  This module assigns infrastructure roles (Manager, Summarizer, …)
based on model size and computes which models can be loaded concurrently.

Agent modules call ``get_model(role)`` instead of hard-coding model names.
"""

from __future__ import annotations

import random

# ── Internal state (populated by init()) ─────────────────────────────────────

_survey: dict | None = None
_role_models: dict[str, str] = {}
_concurrency_info: dict = {}

# The T1 (largest/strongest) model — used for Chief-level operations (grand plan)
CHIEF_MODEL_NAME: str = ""

# Patterns that indicate a vision-only / non-tool-capable model
_VISION_PATTERNS = frozenset({"vision", "moondream", "llava", "bakllava"})

# Hardcoded fallbacks used ONLY if init() was never called (e.g. import-time
# safety during tests or if Ollama is unreachable).
_DEFAULTS: dict[str, str] = {
    "manager":            "llama3.3:70b",
    "manager_execution":  "qwen2.5-coder:32b",   # moderate model for execution phase
    "recruiter":          "llama3.3:70b",
    "consult":            "llama3.3:70b",
    "scenario_explorer":  "llama3.3:70b",
    "product_champion":   "llama3.3:70b",
    "detail_technician":  "qwen2.5-coder:32b",
    "rejector":           "qwen2.5-coder:32b",
    "secretary":          "qwen2.5-coder:32b",
    "researcher":         "qwen2.5-coder:32b",
    "summarizer":         "llama3.1:8b",
    "router":             "llama3.1:8b",
}


# ── Initialisation ───────────────────────────────────────────────────────────

def init(survey: dict, disabled: set[str] | None = None) -> None:
    """Initialise role assignments from a hardware survey.

    Must be called once at startup, before any agent uses ``get_model()``.
    Safe to call again (e.g. after a rescan).

    Parameters
    ----------
    survey   : raw survey dict from hardware_survey.py
    disabled : model names the user unchecked in the startup dialog —
               excluded from role assignment and the worker pool
    """
    global _survey, _role_models, _concurrency_info, CHIEF_MODEL_NAME
    if disabled:
        filtered = {k: v for k, v in survey.get("models", {}).items() if k not in disabled}
        _survey = {**survey, "models": filtered}
    else:
        _survey = survey
    if _survey.get("models"):
        _role_models = _assign_roles(_survey)
        _concurrency_info = _compute_concurrency(_survey)
        CHIEF_MODEL_NAME = _role_models.get("manager", "")


def _assign_roles(survey: dict) -> dict[str, str]:
    """Map infrastructure roles to models using 5 parameter-size tiers.

    Tiers (by parameter count)
    --------------------------
    T1 > 100B  · T2 50-100B  · T3 25-50B  · T4 10-25B  · T5 < 10B

    Within each tier, models are shuffled so consecutive role assignments
    land on different models — avoiding a situation where all roles share
    one model and fall into the same blind spots.

    Fallback: if a target tier is empty the nearest non-empty tier is used,
    searching outward (T±1, T±2, …) so assignment always succeeds with any
    number of installed models.
    """
    models = survey["models"]

    # ── Bucket models by parameter count ─────────────────────────────────────
    def _param(name: str) -> float:
        raw = models[name].get("parameter_size", "")
        try:
            return float(raw.upper().replace("B", "").strip())
        except (ValueError, AttributeError):
            pass
        # Fallback: estimate from RAM size (rough heuristic)
        gb = models[name].get("size_gb", 0)
        if gb > 60:   return 70.0
        if gb > 30:   return 35.0
        if gb > 15:   return 20.0
        if gb > 5:    return 10.0
        return 4.0

    tiers: dict[int, list[str]] = {1: [], 2: [], 3: [], 4: [], 5: []}
    for name in models:
        p = _param(name)
        if   p > 100: tiers[1].append(name)
        elif p > 50:  tiers[2].append(name)
        elif p > 25:  tiers[3].append(name)
        elif p > 10:  tiers[4].append(name)
        else:         tiers[5].append(name)

    # Shuffle within each tier — randomises which model each role gets
    for lst in tiers.values():
        random.shuffle(lst)

    # ── Cycling picker ────────────────────────────────────────────────────────
    # Keeps a per-tier index so consecutive calls to _pick(same_tier)
    # return different models, spreading roles across the available pool.

    _idx: dict[int, int] = {t: 0 for t in tiers}

    def _fallback_order(target: int) -> list[int]:
        order = [target]
        for d in range(1, 5):
            if target - d >= 1: order.append(target - d)
            if target + d <= 5: order.append(target + d)
        return order

    def _pick(target: int) -> str:
        for t in _fallback_order(target):
            pool = tiers[t]
            if pool:
                idx = _idx[t] % len(pool)
                _idx[t] += 1
                return pool[idx]
        # Absolute fallback (shouldn't happen unless survey is empty)
        return next(iter(models))

    return {
        # Planning phase — strongest single model
        "manager":           _pick(1),
        # Execution phase — diverse tier-2/3 choices
        "manager_execution": _pick(2),
        "recruiter":         _pick(2),
        "consult":           _pick(2),
        "scenario_explorer": _pick(3),
        "product_champion":  _pick(2),
        # Mid-tier technical roles — tier 3/4, each gets its own pick
        "detail_technician": _pick(3),
        "secretary":         _pick(3),
        "researcher":        _pick(3),
        "rejector":          _pick(4),
        "summarizer":        _pick(3),
        # Lightweight utility roles — tier 5
        "router":            _pick(5),
    }


def _compute_concurrency(survey: dict) -> dict:
    """Determine which models can stay in RAM simultaneously.

    Principles
    ----------
    1. Manager + Summarizer are always resident.
    2. Remaining RAM is filled greedily with other tool-capable models
       (largest first).
    3. Target: >= 3 different models concurrent.
    4. Fallback: if 3 won't fit, allow the manager to be swapped out so at
       least 2 models (summarizer + one worker) can co-reside.
    """
    models = survey.get("models", {})
    ram = survey.get("system_ram_gb", 64) * 0.85  # reserve 15 % for OS

    manager    = _role_models.get("manager", "")
    summarizer = _role_models.get("summarizer", "")

    always: set[str] = set()
    used = 0.0

    if manager in models:
        always.add(manager)
        used += models[manager]["size_gb"]

    if summarizer in models and summarizer != manager:
        always.add(summarizer)
        used += models[summarizer]["size_gb"]

    remaining = ram - used
    concurrent = set(always)

    others = sorted(
        [n for n in models
         if n not in always and is_tool_capable(n, models[n].get("family", ""))],
        key=lambda n: models[n]["size_gb"],
        reverse=True,
    )

    for name in others:
        if remaining >= models[name]["size_gb"]:
            concurrent.add(name)
            remaining -= models[name]["size_gb"]

    # If fewer than 3 concurrent models, try swapping manager out
    manager_swappable = False
    if len(concurrent) < 3 and others:
        manager_cost = models.get(manager, {}).get("size_gb", 0)
        freed = remaining + manager_cost
        for name in others:
            if name not in concurrent and freed >= models[name]["size_gb"]:
                concurrent.add(name)
                manager_swappable = True
                break

    return {
        "concurrent": concurrent,
        "manager_swappable": manager_swappable,
    }


# ── Public API ───────────────────────────────────────────────────────────────

def get_model(role: str) -> str:
    """Return the model name assigned to *role*.

    Valid roles: ``manager``, ``recruiter``, ``consult``,
    ``scenario_explorer``, ``product_champion``, ``detail_technician``,
    ``rejector``, ``secretary``, ``researcher``, ``summarizer``, ``router``.

    Falls back to hardcoded defaults if ``init()`` has not been called.
    """
    if not _role_models:
        return _DEFAULTS.get(role, "llama3.1:8b")
    return _role_models.get(role, _role_models.get("detail_technician", ""))


def is_tool_capable(name: str, family: str = "") -> bool:
    """Return True if *name* supports Ollama tool calling."""
    return not any(p in name.lower() for p in _VISION_PATTERNS)


def get_tool_capable() -> set[str]:
    """Return all installed models that support tool calling."""
    if not _survey:
        return set()
    return {
        n for n, info in _survey["models"].items()
        if is_tool_capable(n, info.get("family", ""))
    }


def compute_allowed_models() -> list[dict]:
    """Return every usable model with a ``concurrent`` annotation.

    All tool-capable models are included so workers can use any of them.
    Models marked ``concurrent=True`` can run alongside the Manager and
    Summarizer without triggering model swapping in Ollama.
    """
    if not _survey:
        return []

    models = _survey["models"]
    concurrent = _concurrency_info.get("concurrent", set())

    result: list[dict] = []
    for name in sorted(models, key=lambda n: models[n]["size_gb"], reverse=True):
        info = models[name]
        if not is_tool_capable(name, info.get("family", "")):
            continue
        strengths, use_cases = _infer_capabilities(name, info)
        result.append({
            "name":        name,
            "size_gb":     info["size_gb"],
            "strengths":   strengths,
            "use_cases":   use_cases,
            "concurrent":  name in concurrent,
            "description": info.get("description", ""),
        })
    return result


def format_for_recruiter(allowed_models: list[dict]) -> str:
    """Format the model list for injection into the Recruiter prompt."""
    concurrent = [m for m in allowed_models if m.get("concurrent")]
    on_demand  = [m for m in allowed_models if not m.get("concurrent")]

    lines = ["## Available Models for This Session"]

    if concurrent:
        lines.append("\n### Concurrent models (preferred — no RAM swap):")
        lines.append(
            "These models can run alongside the Manager and each other without swapping. "
            "Prefer these when possible.\n"
        )
        for m in concurrent:
            desc = m.get("description") or m["strengths"]
            lines.append(f"- `{m['name']}` ({m['size_gb']} GB) — {desc}")
            lines.append(f"  Best for: {m['use_cases']}")

    if on_demand:
        lines.append(
            "\n### On-demand models (available — may cause a brief swap delay):"
        )
        lines.append(
            "These models require more RAM and may swap out the Manager during loading. "
            "Use them when their strengths clearly match the task.\n"
        )
        for m in on_demand:
            desc = m.get("description") or m["strengths"]
            lines.append(f"- `{m['name']}` ({m['size_gb']} GB) — {desc}")
            lines.append(f"  Best for: {m['use_cases']}")

    lines.append("\nAll listed models are available. Prefer concurrent models for parallel workers. Do not invent model names not listed here.")
    return "\n".join(lines)


def get_survey() -> dict | None:
    """Return the raw survey dict (for display / debugging)."""
    return _survey


def get_concurrency_info() -> dict:
    """Return concurrency metadata (for display / debugging)."""
    return dict(_concurrency_info)


# ── Internal helpers ─────────────────────────────────────────────────────────

def _infer_capabilities(name: str, info: dict) -> tuple[str, str]:
    """Best-effort inference of model strengths from its name & metadata."""
    lo = name.lower()
    params = _parse_param_count(info.get("parameter_size", ""))

    # Coding-oriented models
    if any(k in lo for k in ("coder", "code", "deepseek-coder")):
        if params and params >= 15:
            return (
                "coding, file writing, structured JSON output, tool use",
                "any role that writes source files, implements logic, or outputs structured data",
            )
        return (
            "fast coding, boilerplate generation, simple scripts",
            "quick coding tasks where speed matters — simple scripts, utility functions",
        )

    # Large general models
    if params and params >= 25:
        return (
            "planning, reasoning, multi-step problem solving, writing, analysis",
            "roles that analyse requirements, design architecture, or reason about complex tasks",
        )

    # Medium models
    if params and params >= 10:
        return (
            "general-purpose reasoning, coding, analysis",
            "versatile roles: analysis, moderate coding, structured output",
        )

    # Small / unknown
    return (
        "fast text analysis, classification, summarisation, formatting",
        "lightweight roles: formatting data, classifying text, quick reviews where speed matters",
    )


def _parse_param_count(s: str) -> float | None:
    """Parse ``"70.6B"`` → ``70.6``, or *None* on failure."""
    if not s:
        return None
    try:
        return float(s.upper().replace("B", "").strip())
    except (ValueError, AttributeError):
        return None
