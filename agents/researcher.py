"""
Product Champion in research mode.
Fetches competitor intelligence once before the main deliberation deepens.
Uses fetch_url as its only tool — no file writes, no code execution.
"""
import httpx
from core.ollama_client import chat_with_tools, load_prompt
from core.models import get_model
_SYSTEM = load_prompt("researcher")

_FETCH_TOOL = [
    {
        "type": "function",
        "function": {
            "name": "fetch_url",
            "description": (
                "Fetch the content of a URL. Use for web searches (DuckDuckGo HTML), "
                "GitHub pages, documentation, or any public web resource."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "Full URL to fetch",
                    },
                    "max_chars": {
                        "type": "integer",
                        "description": "Truncate response to this many characters. Default 6000.",
                        "default": 6000,
                    },
                },
                "required": ["url"],
            },
        },
    }
]


def _is_local(url: str) -> bool:
    return any(h in url for h in ("localhost", "127.0.0.1", "0.0.0.0", "::1"))


async def _fetch(name: str, args: dict) -> str:
    if name != "fetch_url":
        return f"unknown tool: {name}"
    url = args.get("url", "")
    max_chars = int(args.get("max_chars", 6000))
    if not url:
        return "error: no url provided"
    try:
        proxies = None if _is_local(url) else None
        async with httpx.AsyncClient(
            timeout=20,
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 (compatible; AIFirm/1.0)"},
        ) as client:
            resp = await client.get(url)
            return f"HTTP {resp.status_code} | {resp.text[:max_chars]}"
    except Exception as e:
        return f"fetch error: {e}"


async def research(task: str, plan: str, scenarios: str = "") -> str:
    """
    Product Champion researches competitors and similar products online.
    Returns a structured research report to enrich deliberation.
    Only call once per session (initial planning phase).
    """
    context = f"## Task\n{task}\n\n## Current Plan\n{plan}\n\n"
    if scenarios:
        context += f"## Design Alternatives Under Consideration\n{scenarios}\n\n"
    context += (
        "Go online and research similar products, competitors, and user pain points. "
        "Use fetch_url to search and read relevant pages. "
        "Then produce your research report."
    )

    result, _ = await chat_with_tools(
        get_model("researcher"),
        _SYSTEM,
        [{"role": "user", "content": context}],
        tools=_FETCH_TOOL,
        tool_executor=_fetch,
        max_iterations=10,   # up to ~5 fetches + thinking
    )
    return result
