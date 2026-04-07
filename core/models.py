"""
Model catalog and RAM budget management.

Determines which models are available for a given session based on a RAM budget.
Always-loaded models (used by firm infrastructure) count against the budget first.
Remaining budget is filled greedily with additional models sorted by usefulness.
"""

# Model catalog: name → size and capabilities
CATALOG: dict[str, dict] = {
    "qwen2.5-coder:32b": {
        "size_gb": 20,
        "strengths": "coding, file writing, structured JSON output, tool use",
        "use_cases": "any role that writes source files, implements logic, or outputs structured data",
    },
    "llama3.3:70b": {
        "size_gb": 40,
        "strengths": "planning, reasoning, multi-step problem solving, writing, analysis",
        "use_cases": "roles that analyse requirements, write documentation, design architecture, or reason about complex tasks",
    },
    "llama3.1:8b": {
        "size_gb": 5,
        "strengths": "fast text analysis, classification, summarisation, formatting",
        "use_cases": "lightweight roles: formatting data, classifying text, quick reviews where speed matters",
    },
    "llama3.2-vision:latest": {
        "size_gb": 8,
        "strengths": "analysing existing image files (screenshots, diagrams, photos)",
        "use_cases": "ONLY for roles that analyse an image file already on disk — cannot write code",
    },
    "qwen2.5-coder:7b": {
        "size_gb": 5,
        "strengths": "fast coding, boilerplate generation, simple scripts",
        "use_cases": "quick coding tasks where speed matters more than quality — simple scripts, utility functions",
    },
}

# These models are always loaded as part of firm infrastructure.
# They count against the budget regardless of whether any worker uses them.
ALWAYS_LOADED: list[str] = ["qwen2.5-coder:32b", "llama3.3:70b"]

# Order to fill remaining budget after always-loaded models are accounted for.
# Earlier = higher priority.
FILL_ORDER: list[str] = [
    "llama3.1:8b",           # already used by Summarizer — near-free marginal cost
    "llama3.2-vision:latest",
    "qwen2.5-coder:7b",
]


def compute_allowed_models(budget_gb: float = 75.0) -> list[dict]:
    """
    Returns the list of models available for this session given a RAM budget.

    Always starts with ALWAYS_LOADED models, then greedily adds from FILL_ORDER
    until the budget is exhausted.

    Returns list of dicts: [{name, size_gb, strengths, use_cases}, ...]
    """
    used_gb = sum(CATALOG[m]["size_gb"] for m in ALWAYS_LOADED if m in CATALOG)
    allowed = [{"name": m, **CATALOG[m]} for m in ALWAYS_LOADED if m in CATALOG]

    for name in FILL_ORDER:
        if name not in CATALOG:
            continue
        model = CATALOG[name]
        if used_gb + model["size_gb"] <= budget_gb:
            allowed.append({"name": name, **model})
            used_gb += model["size_gb"]

    return allowed


def format_for_recruiter(allowed_models: list[dict]) -> str:
    """Format the allowed model list as a section to inject into the Recruiter's message."""
    lines = ["## Available Models for This Session", "You MUST only use models from this list:\n"]
    for m in allowed_models:
        lines.append(f"- `{m['name']}` ({m['size_gb']}GB RAM)")
        lines.append(f"  Use for: {m['use_cases']}")
    lines.append("\nDo not use any model not listed here.")
    return "\n".join(lines)
