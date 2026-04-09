"""
Workspace resolution: safety check + existing project scan.

The workspace is always the directory the user invoked `aifirm` from.
All firm artefacts (logs, blackboard) go into <workspace>/.aifirm/
so the project directory stays clean.
"""

import asyncio
import re
import os
from pathlib import Path


# Directories where dumping project files would be destructive
_HARD_BLOCKED = {
    Path("/"),
    Path("/usr"), Path("/usr/bin"), Path("/usr/local"),
    Path("/etc"), Path("/var"), Path("/tmp"),
    Path("/System"), Path("/Library"), Path("/Applications"),
    Path("/bin"), Path("/sbin"), Path("/dev"),
}

# Extensions that signal "this is a real project directory"
_PROJECT_SIGNALS = {
    ".py", ".js", ".ts", ".go", ".rs", ".java", ".cpp", ".c",
    ".json", ".toml", ".yaml", ".yml", ".md", ".txt", ".html", ".css",
    "Makefile", "Dockerfile", ".gitignore", "requirements.txt",
    "package.json", "pyproject.toml", "Cargo.toml", "go.mod",
}


def initialize_workspace_dirs(workspace: str) -> None:
    """Create meta/ subdirectories inside the workspace if they don't exist."""
    base = Path(workspace) / "meta"
    for subdir in ("tests", "test_results", "reports", "jsons"):
        (base / subdir).mkdir(parents=True, exist_ok=True)


def check_safety(cwd: Path) -> tuple[bool, str]:
    """
    Returns (is_safe, reason_if_not).
    Blocks obviously dangerous paths; warns on broad ones like home/Desktop root.
    """
    home = Path.home()

    # Hard block: system directories
    if cwd in _HARD_BLOCKED:
        return False, f"`{cwd}` is a system directory — refusing to write here."

    # Hard block: parent of home (/Users or /home)
    if cwd in (Path("/Users"), Path("/home")):
        return False, f"`{cwd}` lists all users — too broad."

    # Hard block: home directory itself
    if cwd == home:
        return False, (
            f"`{cwd}` is your home directory. "
            "Navigate into a project folder first."
        )

    # Soft block: Desktop root
    if cwd == home / "Desktop":
        return False, (
            f"`{cwd}` is your Desktop root. "
            "Run from inside a project folder, e.g. `Desktop/my_project/`."
        )

    # Catch-all: anything shallower than 3 path components
    if len(cwd.parts) < 3:
        return False, f"`{cwd}` is too close to the filesystem root."

    return True, ""


def _detect_tech_stack(sources: list[tuple[str, str]]) -> str:
    """
    Infer dominant tech stack from import statements in source files.
    Returns a short description like "tkinter GUI app" or "Flask web app".
    """
    text = " ".join(content for _, content in sources).lower()
    hits = []
    # UI frameworks — order matters (most specific first)
    if "pyqt5" in text or "pyqt6" in text:
        hits.append("PyQt5/6 GUI")
    elif "pyside" in text:
        hits.append("PySide GUI")
    elif "tkinter" in text:
        hits.append("tkinter GUI")
    elif "wx" in text and "import wx" in text:
        hits.append("wxPython GUI")
    # Web frameworks
    if "flask" in text:
        hits.append("Flask web")
    if "fastapi" in text:
        hits.append("FastAPI web")
    if "django" in text:
        hits.append("Django web")
    # Databases
    if "sqlalchemy" in text:
        hits.append("SQLAlchemy ORM")
    if "sqlite3" in text:
        hits.append("sqlite3")
    # Other
    if "pygame" in text:
        hits.append("pygame")
    if "asyncio" in text:
        hits.append("asyncio")
    return ", ".join(hits) if hits else "stdlib only"


def _find_entry_points(workspace: Path, py_files: list[str]) -> list[str]:
    """
    Return relative paths of files containing `if __name__ == "__main__"`.
    """
    entry_points = []
    for rel in py_files:
        try:
            text = (workspace / rel).read_text(errors="replace")
            if '__name__' in text and '__main__' in text:
                entry_points.append(rel)
        except Exception:
            pass
    return entry_points


def scan(workspace: Path) -> dict:
    """
    Scan the workspace for existing files (excluding .aifirm/).
    For INCREMENTAL mode the Manager needs to know the tech stack, entry points,
    and the actual content of key source files — not just filenames.
    """
    ignore_dirs = {".aifirm", ".git", "__pycache__", "node_modules", ".venv", "venv"}
    files: list[str] = []

    for p in sorted(workspace.rglob("*")):
        if any(part in ignore_dirs for part in p.parts):
            continue
        if p.is_file():
            files.append(str(p.relative_to(workspace)))
        if len(files) >= 60:
            files.append("… (truncated)")
            break

    has_files = bool(files)

    # README excerpt
    readme_content = ""
    for name in ("README.md", "README.txt", "README"):
        readme_path = workspace / name
        if readme_path.exists():
            readme_content = readme_path.read_text(errors="replace")[:800]
            break

    if not has_files:
        return {
            "has_existing_files": False,
            "file_count": 0,
            "file_list": [],
            "readme": readme_content,
            "entry_points": [],
            "tech_stack": "",
            "file_contents": {},
        }

    # --- INCREMENTAL: read source file contents ---
    # Priority 1: entry points (files with __main__)
    # Priority 2: top-level .py files
    # Priority 3: requirements.txt / pyproject.toml
    py_files = [f for f in files if f.endswith(".py") and "…" not in f]
    entry_points = _find_entry_points(workspace, py_files)

    # Select files to read — cap total at ~8000 chars across at most 6 files
    to_read: list[str] = []
    # Entry points first
    for ep in entry_points:
        if ep not in to_read:
            to_read.append(ep)
    # Then top-level py files
    for f in py_files:
        if "/" not in f and f not in to_read:
            to_read.append(f)
    # Then requirements/config
    for name in ("requirements.txt", "pyproject.toml", "setup.py"):
        if name in files and name not in to_read:
            to_read.append(name)

    to_read = to_read[:6]  # cap at 6 files

    file_contents: dict[str, str] = {}
    sources: list[tuple[str, str]] = []
    total_chars = 0
    PER_FILE_CAP = 1500
    TOTAL_CAP = 8000

    for rel in to_read:
        if total_chars >= TOTAL_CAP:
            break
        try:
            content = (workspace / rel).read_text(errors="replace")
            excerpt = content[:PER_FILE_CAP]
            file_contents[rel] = excerpt
            sources.append((rel, content))
            total_chars += len(excerpt)
        except Exception:
            pass

    tech_stack = _detect_tech_stack(sources)

    # Append meta/ section — gives Manager visibility into test outputs and reports
    meta_files: list[str] = []
    meta_root = workspace / "meta"
    if meta_root.exists():
        for p in sorted(meta_root.rglob("*")):
            if p.is_file():
                meta_files.append(str(p.relative_to(workspace)))
            if len(meta_files) >= 20:
                break

    return {
        "has_existing_files": has_files,
        "file_count": len([f for f in files if "…" not in f]),
        "file_list": files,
        "readme": readme_content,
        "entry_points": entry_points,
        "tech_stack": tech_stack,
        "file_contents": file_contents,   # rel_path → content excerpt
        "meta_files": meta_files,
    }
