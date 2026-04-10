"""
Router: classifies task into DIRECT | CONSULT | QUICK | BUILD using llama3.1:8b.
Used as the first node in the graph to exit early or route to the right flow.
"""
from core.ollama_client import chat
from core.models import get_model
_SYSTEM = (
    "You are a task classifier. Output exactly one word: DIRECT, CONSULT, QUICK, or BUILD.\n\n"
    "DIRECT — Pure knowledge questions, definitions, explanations. No action, no files.\n"
    "CONSULT — Design or architectural advice, project reviews, or 'should I' questions.\n"
    "QUICK — Self-contained single actions: file organization, renaming or moving files, "
    "simple one-file scripts or utilities, small data transformations, minor edits, "
    "one-shot bug fixes, or direct operational tasks.\n"
    "BUILD — Multi-component software, new applications, substantial features, or anything "
    "needing architectural design, tests, docs, or integration.\n\n"
    "Examples:\n"
    "DIRECT: 'what is async/await in Python'\n"
    "CONSULT: 'should I use PostgreSQL or MongoDB for this project'\n"
    "QUICK: 'organize the photos on my desktop into folders by date'\n"
    "QUICK: 'write a script to rename all jpg files in this folder'\n"
    "QUICK: 'convert this CSV to JSON'\n"
    "QUICK: 'fix the syntax error in main.py'\n"
    "QUICK: 'add a print statement to debug the loop'\n"
    "BUILD: 'build a calculator app'\n"
    "BUILD: 'add OAuth2 authentication to this API'\n"
    "BUILD: 'implement a REST API with tests and documentation'\n\n"
    "Respond with one word only."
)


async def classify(task: str, workspace_scan: dict) -> str:
    """Returns 'DIRECT', 'CONSULT', 'QUICK', or 'BUILD'."""
    raw = await chat(get_model("router"), _SYSTEM, [{"role": "user", "content": f"Task: {task}"}])
    first_line = raw.strip().splitlines()[0].strip().upper()
    for tier in ("DIRECT", "CONSULT", "QUICK", "BUILD"):
        if tier in first_line:
            return tier
    return "BUILD"  # safe default
