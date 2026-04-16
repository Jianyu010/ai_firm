import asyncio
import os
import signal
import sys
from pathlib import Path

import httpx

from core.ollama_client import chat_with_tools
from core.sandbox import get_workspace
from core import firm_memory
from core.features import web_fetch_enabled

# ── Tool definitions (sent to model as JSON schema) ───────────────────────────

_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": (
                "Write a source file to the project workspace. "
                "Use this to create or overwrite .py, .html, .css, .json, .md, or any other file."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Relative path within the workspace, e.g. 'calculator.py' or 'src/main.py'",
                    },
                    "content": {
                        "type": "string",
                        "description": "Full file content to write.",
                    },
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read an existing file from the project workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Relative path within the workspace.",
                    },
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List all files currently in the project workspace.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_python",
            "description": (
                "Execute a Python snippet in the workspace directory and return stdout + stderr. "
                "Use this to verify code works, run tests, or check imports."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "description": "Python code to execute.",
                    },
                    "timeout": {
                        "type": "integer",
                        "description": "Timeout in seconds (default 30).",
                    },
                },
                "required": ["code"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "shell",
            "description": (
                "Run a shell command in the workspace directory. "
                "Use for pip install, creating directories, running scripts, etc."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "Shell command to run.",
                    },
                    "timeout": {
                        "type": "integer",
                        "description": "Timeout in seconds (default 30).",
                    },
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_url",
            "description": (
                "Fetch the content of a URL and return the response text. "
                "Use for downloading data, reading documentation, or scraping web content."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "The URL to fetch.",
                    },
                    "max_chars": {
                        "type": "integer",
                        "description": "Truncate response to this many characters (default 8000).",
                    },
                },
                "required": ["url"],
            },
        },
    },
]


def _available_tools() -> list[dict]:
    tools = list(_TOOLS)
    if web_fetch_enabled():
        return tools
    return [tool for tool in tools if tool.get("function", {}).get("name") != "fetch_url"]


# ── Meta-path redirect helper ─────────────────────────────────────────────────

import re as _re

def _redirect_meta_path(rel_path: str) -> str:
    """Redirect bare filenames to appropriate meta/ subdirectories."""
    # Only redirect paths with no directory component (bare filenames in workspace root)
    if "/" in rel_path or "\\" in rel_path:
        return rel_path
    name = rel_path
    if _re.match(r"(test_.+\.py|.+_test\.py)$", name):
        return f"meta/tests/{name}"
    if _re.match(r"(.+_results\.md|.+_report\.md|test_output.*\.md)$", name):
        return f"meta/test_results/{name}"
    if _re.match(r"(gate_report.*|phase_report.*|summary.*\.md)$", name):
        return f"meta/reports/{name}"
    if _re.match(r"(gate_feedback\.json|plan\.json|.+_state\.json|.+feedback.*\.json)$", name):
        return f"meta/jsons/{name}"
    return rel_path


# ── Tool executor ─────────────────────────────────────────────────────────────

async def _execute_tool(name: str, args: dict, workspace: Path, files_written: list[str]) -> str:
    if name == "write_file":
        rel = _redirect_meta_path(args.get("path", "").lstrip("/"))
        dest = (workspace / rel).resolve()
        # Safety: must stay inside workspace
        if not str(dest).startswith(str(workspace)):
            return f"ERROR: path '{rel}' escapes the workspace."
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(args.get("content", ""))
        files_written.append(rel)
        return f"Written: {rel} ({len(args.get('content',''))} chars)"

    if name == "read_file":
        rel = args.get("path", "").lstrip("/")
        dest = (workspace / rel).resolve()
        if not dest.exists():
            return f"ERROR: {rel} does not exist."
        return dest.read_text()

    if name == "list_files":
        files = sorted(
            str(p.relative_to(workspace))
            for p in workspace.rglob("*")
            if p.is_file() and ".aifirm" not in p.parts
        )
        return "\n".join(files) if files else "(empty)"

    if name == "run_python":
        code = args.get("code", "")
        timeout = int(args.get("timeout", 30))
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-c", code,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(workspace),
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            start_new_session=True,
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except ProcessLookupError:
                proc.kill()
            await proc.communicate()
            return f"TIMEOUT after {timeout}s"
        out = stdout_b.decode().strip()
        err = stderr_b.decode().strip()
        parts = [f"exit {proc.returncode}"]
        if out:
            parts.append(f"stdout:\n{out[:800]}")
        if err:
            parts.append(f"stderr:\n{err[:800]}")
        return "\n".join(parts)

    if name == "shell":
        command = args.get("command", "")
        timeout = int(args.get("timeout", 30))
        proc = await asyncio.create_subprocess_shell(
            command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(workspace),
            start_new_session=True,
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except ProcessLookupError:
                proc.kill()
            await proc.communicate()
            return f"TIMEOUT after {timeout}s"
        out = stdout_b.decode().strip()
        err = stderr_b.decode().strip()
        parts = [f"exit {proc.returncode}"]
        if out:
            parts.append(f"stdout:\n{out[:800]}")
        if err:
            parts.append(f"stderr:\n{err[:800]}")
        return "\n".join(parts)

    if name == "fetch_url":
        if not web_fetch_enabled():
            return "ERROR: fetch_url is disabled by configuration."
        url = args.get("url", "")
        max_chars = int(args.get("max_chars", 8000))
        try:
            async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
                resp = await client.get(url, headers={"User-Agent": "Mozilla/5.0"})
            return f"HTTP {resp.status_code}\n{resp.text[:max_chars]}"
        except Exception as e:
            return f"ERROR fetching {url}: {e}"

    return f"ERROR: unknown tool '{name}'"


# ── Public API ────────────────────────────────────────────────────────────────

async def execute(role: dict, prior_outputs: list[dict] | None = None, on_tool_call=None) -> dict:
    """
    Run a worker role using the tool-calling agent loop.
    Returns the role dict enriched with 'output', 'files_written', and 'sandbox' keys.
    on_tool_call: optional async (name, args) -> None for display updates.
    """
    workspace = get_workspace()
    if workspace is None:
        raise RuntimeError(
            "Workspace not initialized; refusing to fall back to the process working directory."
        )

    files_written: list[str] = []
    tool_events: list[dict] = []

    constitution = firm_memory.get_constitution()
    constitution_section = (
        f"## Task Constitution (read-only — do not modify)\n{constitution}\n\n---\n\n"
        if constitution else ""
    )
    gate_feedback = role.get("_gate_feedback", "")
    gate_section = (
        f"\n\n## GATE REVISION REQUIREMENTS — YOU MUST FIX EVERY ITEM BELOW BEFORE PROCEEDING\n"
        f"{gate_feedback}\n"
        if gate_feedback else ""
    )
    verify_error = role.get("_verify_error", "")
    verify_section = (
        f"\n\n## VERIFICATION FAILURE — FIX ONLY THIS ERROR\n"
        f"Your code failed automated verification with the following error:\n\n"
        f"```\n{verify_error}\n```\n\n"
        f"Fix ONLY the error shown above. Do not change anything else. "
        f"Re-write the corrected file(s) using write_file.\n"
        if verify_error else ""
    )
    resume_brief = role.get("_resume_brief", "")
    resume_section = (
        f"\n\n## RESUME CONTEXT — CONTINUE, DO NOT RESTART FROM SCRATCH\n"
        f"{resume_brief}\n"
        if resume_brief else ""
    )
    tool_experience = role.get("_tool_experience", "")
    tool_experience_section = (
        f"\n\n## RELEVANT TOOL EXPERIENCE\n"
        f"{tool_experience}\n"
        if tool_experience else ""
    )
    mnemonic_context = role.get("_mnemonic_context", "")
    mnemonic_section = (
        f"\n\n{mnemonic_context}\n"
        if mnemonic_context else ""
    )
    system = (
        f"{constitution_section}"
        f"{role['backstory']}\n\n"
        f"## Your Deliverable\n{role['output_format']}\n"
        f"{gate_section}"
        f"{verify_section}\n"
        f"{resume_section}\n"
        f"{tool_experience_section}\n"
        f"{mnemonic_section}\n"
        f"## Workspace\n"
        f"Project directory: `{workspace}`\n"
        f"Use the provided tools to write source files, read existing files, and verify your work. "
        f"Call write_file to create each deliverable. "
        f"Call run_python or shell to verify it works. "
        f"When you are satisfied, respond with a brief summary of what you produced."
    )

    content = role["task"]
    if prior_outputs:
        context_blocks = "\n\n".join(
            f"### From: {p['title']} ({p['role_id']})\n{p['output']}"
            for p in prior_outputs
        )
        content = (
            f"## Context — outputs from prior agents\n\n"
            f"{context_blocks}\n\n"
            f"---\n\n"
            f"## Your Task\n\n{content}"
        )

    messages = [{"role": "user", "content": content}]

    async def executor(name: str, args: dict) -> str:
        before_files = list(files_written)
        result = await _execute_tool(name, args, workspace, files_written)
        new_files = [p for p in files_written if p not in before_files]
        lower = result.lower()
        success = not (
            lower.startswith("error:")
            or lower.startswith("unknown tool:")
            or lower.startswith("timeout")
            or "syntaxerror" in lower
            or "traceback" in lower
        )
        failure_mode = ""
        if not success:
            failure_mode = result.splitlines()[0][:240] if result else f"{name} failed"
        event = {
            "timestamp": "",
            "task": role.get("task", ""),
            "phase": int(role.get("_current_phase", 1)),
            "role_id": role.get("role_id", ""),
            "role_title": role.get("title", ""),
            "tool": name,
            "args": args,
            "result_summary": result[:1500],
            "success": success,
            "failure_mode": failure_mode,
            "files_created": new_files,
            "context_note": role.get("title", ""),
        }
        tool_events.append(event)
        firm_memory.append_tool_event(
            task=event["task"],
            phase=event["phase"],
            role_id=event["role_id"],
            role_title=event["role_title"],
            tool=name,
            args=args,
            result_summary=event["result_summary"],
            success=success,
            failure_mode=failure_mode,
            files_created=new_files,
            context_note=event["context_note"],
        )
        return result

    final_text, _ = await chat_with_tools(
        model=role["model"],
        system=system,
        messages=messages,
        tools=_available_tools(),
        tool_executor=executor,
        on_tool_call=on_tool_call,
    )

    sandbox_result = {
        "ran": len(files_written) > 0,
        "exit_code": 0,
        "stdout": "",
        "stderr": "",
        "files_created": files_written,
    }
    experiences = firm_memory.distill_tool_events(
        tool_events,
        task=role.get("task", ""),
        phase=int(role.get("_current_phase", 1)),
        role_id=role.get("role_id", ""),
        role_title=role.get("title", ""),
    )
    for exp in experiences:
        firm_memory.append_tool_experience(**exp)

    return {**role, "output": final_text, "sandbox": sandbox_result, "tool_events": tool_events}
