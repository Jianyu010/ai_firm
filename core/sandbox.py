import asyncio
import re
import os
import sys
from pathlib import Path

_workspace: Path | None = None


def init(workspace: Path) -> None:
    global _workspace
    _workspace = workspace


def get_workspace() -> Path | None:
    return _workspace


def _extract_code(text: str) -> tuple[str | None, str | None]:
    """
    Returns (code, filename).
    Tries to find an explicit filename in the code fence header:
        ```python # calculator.py
    Falls back to None for filename.
    """
    # With filename hint in fence header
    match = re.search(r"```(?:python)?\s*#\s*([\w\-./]+\.py)\s*\n(.*?)```", text, re.DOTALL)
    if match:
        return _sanitize(match.group(2).strip()), match.group(1).strip()

    # Plain code block, no filename hint
    match = re.search(r"```(?:python)?\s*\n(.*?)```", text, re.DOTALL)
    if match:
        return _sanitize(match.group(1).strip()), None

    return None, None


def _sanitize(code: str) -> str:
    """Strip Unicode box-drawing / block characters that LLMs sometimes emit inside code blocks."""
    # Box Drawing (U+2500–U+257F) and Block Elements (U+2580–U+259F)
    return re.sub(r"[\u2500-\u259f]", "", code)


async def run(worker_output: str, role_id: str = "output", timeout: int = 30) -> dict:
    """
    1. Extract Python code from worker output.
    2. Save it to workspace/{role_id}.py (always — even if execution fails).
    3. Run it inside the workspace so any file writes the code does also persist.
    """
    code, hint_filename = _extract_code(worker_output)
    if not code:
        return {
            "ran": False, "stdout": "", "stderr": "No Python code block found.",
            "exit_code": None, "workspace": None, "files_created": [],
        }

    ws = _workspace
    if ws is None:
        return {
            "ran": False,
            "stdout": "",
            "stderr": (
                "Workspace not initialized; refusing to run code outside the project workspace."
            ),
            "exit_code": None,
            "workspace": None,
            "files_created": [],
        }
    aifirm_dir = ws / ".aifirm"
    scripts_dir = aifirm_dir / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)

    # All scripts go inside .aifirm/scripts/ — never in the workspace root.
    # Only files the code explicitly writes (open(), makedirs, etc.) appear in workspace.
    save_name = hint_filename or f"{role_id}.py"
    save_name = Path(save_name).name  # sanitise
    script_path = scripts_dir / save_name
    script_path.write_text(code)

    # Snapshot workspace before run to detect intentional file writes
    before = set(
        p for p in ws.rglob("*")
        if p.is_file() and ".aifirm" not in p.parts
    )

    # Runner also lives in .aifirm/scripts/
    runner = scripts_dir / "_run.py"
    runner.write_text(code)

    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, str(runner),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(ws),
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.communicate()
            return {
                "ran": True, "stdout": "", "stderr": f"Timed out after {timeout}s.",
                "exit_code": -1, "workspace": str(ws),
                "files_created": [save_name],
            }

        after = set(
            p for p in ws.rglob("*")
            if p.is_file() and ".aifirm" not in p.parts
        )
        # Always include the saved code file + anything the code wrote
        # Only report files the code intentionally wrote to the workspace
        new_files = sorted(str(p.relative_to(ws)) for p in (after - before))

        return {
            "ran": True,
            "stdout": stdout_bytes.decode().strip(),
            "stderr": stderr_bytes.decode().strip(),
            "exit_code": proc.returncode,
            "workspace": str(ws),
            "files_created": new_files,
        }
    finally:
        pass
