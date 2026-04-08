"""
Router: classifies task into DIRECT | CONSULT | BUILD using llama3.1:8b.
Used as the first node in the graph to exit early or route to the right flow.
"""
from core.ollama_client import chat
from core.models import get_model
_SYSTEM = (
    "You are a task classifier. Output exactly one word: DIRECT, CONSULT, or BUILD.\n\n"
    "DIRECT — General knowledge questions, definitions, explanations. No project work needed.\n"
    "CONSULT — Design or architectural advice, project reviews, 'should I' questions about a project.\n"
    "BUILD — Tasks that require creating or modifying files, implementing features, or building something.\n\n"
    "Examples:\n"
    "DIRECT: 'what is the definition of quantum mechanics'\n"
    "DIRECT: 'what does async mean in Python'\n"
    "CONSULT: 'is adding a dark mode to the calculator a good idea'\n"
    "CONSULT: 'how about a new UI for this project'\n"
    "CONSULT: 'review my project structure'\n"
    "BUILD: 'build a calculator app'\n"
    "BUILD: 'add a login system'\n"
    "BUILD: 'implement the export feature'\n\n"
    "Respond with one word only."
)


async def classify(task: str, workspace_scan: dict) -> str:
    """Returns 'DIRECT', 'CONSULT', or 'BUILD'."""
    raw = await chat(get_model("router"), _SYSTEM, [{"role": "user", "content": f"Task: {task}"}])
    first_line = raw.strip().splitlines()[0].strip().upper()
    for tier in ("DIRECT", "CONSULT", "BUILD"):
        if tier in first_line:
            return tier
    return "BUILD"  # safe default
