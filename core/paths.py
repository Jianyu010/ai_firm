"""
Shared project paths for AI Firm.

Project-level persistent data lives under ``database/`` in the repository root.
Task-level runtime artifacts still live inside each workspace's ``.aifirm/``.
"""
from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATABASE_DIR = PROJECT_ROOT / "database"
