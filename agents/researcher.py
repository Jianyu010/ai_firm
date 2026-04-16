"""
Product Champion in research mode.
Fetches competitor intelligence once before the main deliberation deepens.
Uses fetch_url as its only tool — no file writes, no code execution.
"""
import re
import urllib.parse
import httpx
from core.ollama_client import chat_with_tools, load_prompt
from core import firm_memory
from core import knowledge as knowledge_mod
from core.display import ui
from core.models import get_model
from core.features import web_fetch_enabled
_SYSTEM = load_prompt("researcher")


async def _ddg_search(query: str, max_results: int = 5) -> str:
    """
    Pre-fetch DuckDuckGo HTML search results for *query* and return a
    markdown block of titles + snippets so the model has concrete leads
    to follow up with fetch_url, rather than having to construct the
    search URL itself (which many models skip or do incorrectly).
    """
    encoded = urllib.parse.quote_plus(query)
    url = f"https://html.duckduckgo.com/html/?q={encoded}"
    try:
        async with httpx.AsyncClient(
            timeout=15,
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"},
        ) as client:
            resp = await client.get(url)
        html = resp.text

        # Extract result links and snippets from DDG HTML
        titles   = re.findall(r'class="result__a"[^>]*>([^<]+)</a>', html)
        urls_raw = re.findall(r'class="result__url"[^>]*>\s*([^\s<]+)', html)
        snippets = re.findall(r'class="result__snippet"[^>]*>([^<]+)</a>', html)

        results = []
        for i in range(min(max_results, len(titles))):
            title   = titles[i].strip()
            link    = urls_raw[i].strip() if i < len(urls_raw) else ""
            snippet = snippets[i].strip() if i < len(snippets) else ""
            results.append(f"- **{title}** ({link})\n  {snippet}")

        if not results:
            return "(DuckDuckGo search returned no parseable results — fetch pages directly.)"
        return "## Pre-fetched Search Results\n\n" + "\n".join(results)
    except Exception as e:
        return f"(Search pre-fetch failed: {e} — use fetch_url to search manually.)"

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
    if not web_fetch_enabled():
        return (
            "## Research Unavailable\n\n"
            "Online URL fetch is currently disabled by configuration, so no web research was performed. "
            "Proceed using workspace context, firm memory, and design review only."
        )

    # Pre-fetch DDG results so the model has concrete leads — models often skip
    # the search step entirely when left to construct the URL themselves.
    search_results = await _ddg_search(task[:120])

    context = f"## Task\n{task}\n\n## Current Plan\n{plan}\n\n"
    if scenarios:
        context += f"## Design Alternatives Under Consideration\n{scenarios}\n\n"
    context += (
        f"{search_results}\n\n"
        "The search results above were pre-fetched for you. "
        "Use fetch_url to open the most relevant links from the list and read them in depth. "
        "Then produce your research report."
    )

    _fetched_urls: list[str] = []
    tool_events: list[dict] = []

    async def _tracked_fetch(name: str, args: dict) -> str:
        result = await _fetch(name, args)
        if name == "fetch_url":
            url = args.get("url", "")
            if url:
                _fetched_urls.append(url)
            lower = result.lower()
            success = not (lower.startswith("fetch error:") or lower.startswith("error:") or "http 4" in lower or "http 5" in lower)
            failure_mode = ""
            if not success:
                failure_mode = result.splitlines()[0][:240] if result else "fetch_url failed"
            event = {
                "task": task,
                "phase": 0,
                "role_id": "researcher",
                "role_title": "Researcher",
                "tool": "fetch_url",
                "args": args,
                "result_summary": result[:1500],
                "success": success,
                "failure_mode": failure_mode,
                "files_created": [],
                "context_note": "Researching external context before deliberation.",
            }
            tool_events.append(event)
            firm_memory.append_tool_event(
                task=task,
                phase=0,
                role_id="researcher",
                role_title="Researcher",
                tool="fetch_url",
                args=args,
                result_summary=event["result_summary"],
                success=success,
                failure_mode=failure_mode,
                files_created=[],
                context_note=event["context_note"],
            )
        return result

    result, _ = await chat_with_tools(
        get_model("researcher"),
        _SYSTEM,
        [{"role": "user", "content": context}],
        tools=_FETCH_TOOL,
        tool_executor=_tracked_fetch,
        max_iterations=10,   # up to ~5 fetches + thinking
    )

    # Workstream 6C: Store research outputs in the KB
    if result:
        experiences = firm_memory.distill_tool_events(
            tool_events,
            task=task,
            phase=0,
            role_id="researcher",
            role_title="Researcher",
        )
        for exp in experiences:
            firm_memory.append_tool_experience(**exp)
        try:
            kb = knowledge_mod.kb()
            if getattr(kb, "_ready", False):
                tags = firm_memory._extract_tags(task)
                source = _fetched_urls[0] if _fetched_urls else "research_session"
                kb.add_fact(
                    content=result[:2000],
                    source=source,
                    tags=tags,
                    task=task,
                )
                kb.add_pattern(
                    content=result[:1200],
                    pattern_type="PLANNING",
                    tags=tags,
                    outcome="SUCCESS",
                )
                ui.log_event(
                    f"[cyan]KB[/cyan] research saved: {max(1, len(_fetched_urls))} source(s), "
                    f"{len(result)} chars"
                )
            else:
                status = getattr(kb, "_status", "knowledge base unavailable")
                ui.log_event(
                    f"[dim yellow]KB[/dim yellow] research not saved — {status}"
                )
        except Exception as exc:
            ui.log_event(f"[dim yellow]KB[/dim yellow] research save failed: {exc}")

    return result
