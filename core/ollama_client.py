import json
import os
import re
import ollama
from pathlib import Path

# Bypass system proxy for local Ollama — proxy intercepts localhost and returns 502
os.environ.setdefault("no_proxy", "localhost,127.0.0.1")
os.environ.setdefault("NO_PROXY", "localhost,127.0.0.1")

_client = ollama.AsyncClient(host="http://127.0.0.1:11434")

# KV-cache size per model. Keeps VRAM usage predictable and allows concurrent
# model loading. Values chosen to comfortably cover the heaviest inputs this
# app produces (~12–16K tokens for a full deliberation transcript + plan).
_CTX: dict[str, int] = {
    "Qwen3.5:122b":          32768,
    "llama3.3:70b":          16384,
    "llama3:70b":            16384,
    "qwen2.5-coder:32b":     16384,
    "llama3.1:8b":            8192,
    "llama3.2-vision:latest": 8192,
    "moondream:latest":       4096,
}


def get_ctx_map() -> dict[str, int]:
    """Return a copy of the current context-size map."""
    return dict(_CTX)


def update_ctx_map(new_entries: dict[str, int]) -> None:
    """Merge *new_entries* into the context-size map (additive)."""
    _CTX.update(new_entries)


async def list_installed_models() -> set[str]:
    """Return the set of model names currently installed in Ollama."""
    try:
        response = await _client.list()
        return {m.model for m in response.models}
    except Exception:
        return set()  # if unreachable, don't filter — let Ollama report missing at call time


async def chat(model: str, system: str, messages: list[dict]) -> str:
    """Single async call to Ollama. Returns the response text."""
    full_messages = [{"role": "system", "content": system}] + messages
    options = {"num_ctx": _CTX.get(model, 8192)}
    response = await _client.chat(model=model, messages=full_messages, keep_alive=-1, options=options)
    return response.message.content


def _parse_text_tool_calls(content: str) -> list[dict] | None:
    """
    qwen2.5-coder and some other local models emit tool calls as JSON text
    rather than structured tool_calls. Detect and parse them.

    Handles:
      {"name": "fn", "arguments": {...}}
      [{"name": "fn", "arguments": {...}}, ...]
      ```json\n{...}\n```
    Returns list of {"name": str, "arguments": dict} or None if not a tool call.
    """
    text = content.strip()
    # Strip markdown code fences
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    text = text.strip()

    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None

    # Single call
    if isinstance(data, dict) and "name" in data and "arguments" in data:
        return [data]
    # Array of calls
    if isinstance(data, list) and all(
        isinstance(c, dict) and "name" in c and "arguments" in c for c in data
    ):
        return data

    return None


async def chat_with_tools(
    model: str,
    system: str,
    messages: list[dict],
    tools: list[dict],
    tool_executor,          # async callable: (name, args) -> str
    max_iterations: int = 20,
    on_tool_call=None,      # optional async callback: (name, args) -> None
) -> tuple[str, list[dict]]:
    """
    Agentic loop: send messages, execute tool calls, feed results back, repeat.
    Handles both structured tool_calls (OpenAI-style) and JSON-in-content fallback
    (qwen2.5-coder and similar models that emit tool calls as plain JSON text).
    Returns (final_text, updated_messages).
    """
    history = list(messages)
    full_messages = [{"role": "system", "content": system}] + history
    options = {"num_ctx": _CTX.get(model, 8192)}

    for _ in range(max_iterations):
        response = await _client.chat(model=model, messages=full_messages, tools=tools, keep_alive=-1, options=options)
        msg = response.message
        content = msg.content or ""

        # ── Structured tool calls (native Ollama API) ────────────────────────
        if msg.tool_calls:
            full_messages.append({
                "role": "assistant",
                "content": content,
                "tool_calls": msg.tool_calls,
            })
            for tc in msg.tool_calls:
                name = tc.function.name
                args = tc.function.arguments or {}
                if on_tool_call:
                    await on_tool_call(name, args)
                result = await tool_executor(name, args)
                full_messages.append({"role": "tool", "content": str(result)})
            continue

        # ── JSON-in-content fallback (qwen2.5-coder etc.) ───────────────────
        parsed = _parse_text_tool_calls(content)
        if parsed:
            full_messages.append({"role": "assistant", "content": content})
            for call in parsed:
                name = call["name"]
                args = call.get("arguments", {})
                if on_tool_call:
                    await on_tool_call(name, args)
                result = await tool_executor(name, args)
                full_messages.append({"role": "tool", "content": str(result)})
            continue

        # ── Plain text — model is done ───────────────────────────────────────
        return content, history

    # Hit iteration cap
    last = next((m for m in reversed(full_messages) if m["role"] == "assistant"), None)
    return (last["content"] if last else ""), history


async def close() -> None:
    """Close the shared Ollama HTTP client to allow clean event-loop shutdown."""
    await _client._client.aclose()


def load_prompt(name: str) -> str:
    """Load a system prompt from prompts/<name>.md"""
    path = Path(__file__).parent.parent / "prompts" / f"{name}.md"
    return path.read_text()
