"""
core/knowledge.py — Obsidian + ChromaDB knowledge base for AI Firm.

Storage (firm-level, project-local):
  <project>/database/knowledge/chroma/   — ChromaDB persistent client
  <project>/database/knowledge/vault/    — Obsidian vault

Collections: facts, patterns
Embedding model: all-MiniLM-L6-v2 (sentence-transformers, ~80MB, fully local)
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Optional
from core.paths import DATABASE_DIR

_FIRM_KNOWLEDGE = DATABASE_DIR / "knowledge"
_CHROMA_DIR = _FIRM_KNOWLEDGE / "chroma"
_VAULT_DIR = _FIRM_KNOWLEDGE / "vault"

_VAULT_FOLDERS = ["Inbox", "Facts", "Patterns", "Tasks", "Firm", "Templates"]

_FACT_TEMPLATE = """\
---
type: fact
source: ""
tags: []
task: ""
date: ""
---

# Fact

> Content goes here.
"""

_PATTERN_TEMPLATE = """\
---
type: pattern
pattern_type: ""
tags: []
outcome: ""
date: ""
---

# Pattern

> Content goes here.
"""

_TYPE_EMOJI = {
    "fact": "📌",
    "CODING": "💻",
    "PLANNING": "🗺",
    "UI": "🎨",
    "ENVIRONMENT": "⚙",
    "FAILURE_RECOVERY": "🔧",
}


class KnowledgeBase:
    """ChromaDB + Obsidian vault knowledge base."""

    def __init__(self) -> None:
        self._client = None
        self._model = None
        self._facts = None
        self._patterns = None
        self._ready = False
        self._status = "Knowledge base not initialized yet."
        self._init()

    def _init(self) -> None:
        try:
            import chromadb
            from sentence_transformers import SentenceTransformer

            _FIRM_KNOWLEDGE.mkdir(parents=True, exist_ok=True)
            _CHROMA_DIR.mkdir(parents=True, exist_ok=True)
            _VAULT_DIR.mkdir(parents=True, exist_ok=True)

            # Create vault folder structure
            for folder in _VAULT_FOLDERS:
                (_VAULT_DIR / folder).mkdir(exist_ok=True)

            # Write templates on first init
            fact_tpl = _VAULT_DIR / "Templates" / "fact_template.md"
            if not fact_tpl.exists():
                fact_tpl.write_text(_FACT_TEMPLATE)
            pat_tpl = _VAULT_DIR / "Templates" / "pattern_template.md"
            if not pat_tpl.exists():
                pat_tpl.write_text(_PATTERN_TEMPLATE)

            self._client = chromadb.PersistentClient(path=str(_CHROMA_DIR))
            self._model = SentenceTransformer("all-MiniLM-L6-v2")
            self._facts = self._client.get_or_create_collection("facts")
            self._patterns = self._client.get_or_create_collection("patterns")
            self._ready = True
            self._status = f"Ready — storage at {_FIRM_KNOWLEDGE}"
        except ImportError as exc:
            self._ready = False
            self._status = (
                "Dependencies unavailable — install chromadb and sentence-transformers "
                f"({exc})"
            )
        except Exception as exc:
            self._ready = False
            self._status = f"Initialization failed: {exc}"

    def _embed(self, text: str) -> list[float]:
        return self._model.encode([text])[0].tolist()

    def _vault_note(self, folder: str, title: str, content: str, frontmatter: dict) -> None:
        """Write an Obsidian markdown note with YAML frontmatter."""
        safe_title = re.sub(r"[^\w\s\-]", "", title)[:60].strip().replace(" ", "_")
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = _VAULT_DIR / folder / f"{timestamp}_{safe_title}.md"
        fm_lines = ["---"]
        for k, v in frontmatter.items():
            if isinstance(v, list):
                fm_lines.append(f"{k}: {json.dumps(v)}")
            else:
                fm_lines.append(f"{k}: {json.dumps(str(v))}")
        fm_lines.append("---")
        note = "\n".join(fm_lines) + f"\n\n# {safe_title}\n\n{content}\n"
        path.write_text(note)

    def add_fact(
        self,
        content: str,
        source: str,
        tags: list[str],
        task: str = "",
    ) -> None:
        """Add a fact to ChromaDB and write an Obsidian note."""
        if not self._ready:
            return
        date = datetime.now().strftime("%Y-%m-%d")
        doc_id = f"fact_{datetime.now().strftime('%Y%m%d%H%M%S%f')}"
        embedding = self._embed(content)
        metadata = {
            "source": source,
            "tags": json.dumps(tags),
            "task": task,
            "date": date,
            "type": "fact",
        }
        self._facts.add(
            ids=[doc_id],
            embeddings=[embedding],
            documents=[content],
            metadatas=[metadata],
        )
        self._vault_note(
            "Facts",
            content[:40],
            content,
            {"type": "fact", "source": source, "tags": tags, "task": task, "date": date},
        )

    def add_pattern(
        self,
        content: str,
        pattern_type: str,
        tags: list[str],
        outcome: str = "SUCCESS",
    ) -> None:
        """Add a pattern to ChromaDB and write an Obsidian note."""
        if not self._ready:
            return
        date = datetime.now().strftime("%Y-%m-%d")
        doc_id = f"pat_{datetime.now().strftime('%Y%m%d%H%M%S%f')}"
        embedding = self._embed(content)
        metadata = {
            "pattern_type": pattern_type,
            "tags": json.dumps(tags),
            "outcome": outcome,
            "date": date,
            "type": "pattern",
        }
        self._patterns.add(
            ids=[doc_id],
            embeddings=[embedding],
            documents=[content],
            metadatas=[metadata],
        )
        self._vault_note(
            "Patterns",
            content[:40],
            content,
            {"type": "pattern", "pattern_type": pattern_type, "tags": tags,
             "outcome": outcome, "date": date},
        )

    def query(
        self,
        query_text: str,
        collection: str = "all",
        n_results: int = 5,
        tag_filter: Optional[list[str]] = None,
    ) -> list[dict]:
        """Query one or both collections, returning sorted results."""
        if not self._ready:
            return []
        embedding = self._embed(query_text)
        results = []

        def _search(coll, coll_name: str) -> None:
            try:
                res = coll.query(
                    query_embeddings=[embedding],
                    n_results=min(n_results * 2, max(1, coll.count())),
                    include=["documents", "metadatas", "distances"],
                )
                docs = res.get("documents", [[]])[0]
                metas = res.get("metadatas", [[]])[0]
                dists = res.get("distances", [[]])[0]
                for doc, meta, dist in zip(docs, metas, dists):
                    if tag_filter:
                        stored_tags = json.loads(meta.get("tags", "[]"))
                        if not any(t in stored_tags for t in tag_filter):
                            continue
                    results.append({
                        "content": doc,
                        "metadata": meta,
                        "collection": coll_name,
                        "distance": dist,
                    })
            except Exception:
                pass

        if collection in ("all", "facts"):
            _search(self._facts, "facts")
        if collection in ("all", "patterns"):
            _search(self._patterns, "patterns")

        results.sort(key=lambda r: r["distance"])
        return results[:n_results]

    def format_for_prompt(
        self,
        query_text: str,
        tags: list[str],
        max_tokens: int = 800,
    ) -> str:
        """Return formatted KB results for Manager prompt injection."""
        if not self._ready:
            return ""
        results = self.query(query_text, n_results=8, tag_filter=tags)
        if not results:
            return ""

        lines = ["## Relevant Firm Knowledge (from past runs)"]
        char_budget = max_tokens * 4
        total = len(lines[0])

        for r in results:
            meta = r.get("metadata", {})
            coll = r.get("collection", "")
            pt = meta.get("pattern_type", "")
            key = pt if pt else ("fact" if coll == "facts" else "pattern")
            emoji = _TYPE_EMOJI.get(key, "•")
            line = f"{emoji} {r['content']}"
            if total + len(line) + 1 > char_budget:
                lines.append("[...truncated for context budget]")
                break
            lines.append(line)
            total += len(line) + 1

        return "\n".join(lines) if len(lines) > 1 else ""


# Module-level singleton
_kb_instance: KnowledgeBase | None = None


def kb() -> KnowledgeBase:
    """Return the module-level KnowledgeBase singleton."""
    global _kb_instance
    if _kb_instance is None:
        _kb_instance = KnowledgeBase()
    return _kb_instance
