"""
Hardware survey — discovers system RAM, installed Ollama models, and their
actual RAM footprint when loaded with the configured context length.

Results are cached to database/hardware_survey.json and reused on subsequent
launches. A rescan can be triggered manually from the GUI.
"""

import asyncio
import json
import platform
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Callable

import ollama
from core.paths import DATABASE_DIR

SURVEY_PATH = DATABASE_DIR / "hardware_survey.json"
_HOST = "http://127.0.0.1:11434"


# ---------------------------------------------------------------------------
# System RAM detection
# ---------------------------------------------------------------------------

def _get_system_ram_gb() -> float:
    """Return total system RAM in GB."""
    try:
        if platform.system() == "Darwin":
            out = subprocess.run(
                ["sysctl", "-n", "hw.memsize"],
                capture_output=True, text=True, timeout=5,
            )
            return int(out.stdout.strip()) / (1024 ** 3)
        elif platform.system() == "Linux":
            with open("/proc/meminfo") as f:
                for line in f:
                    if line.startswith("MemTotal:"):
                        return int(line.split()[1]) / (1024 ** 2)
    except Exception:
        pass
    return 64.0  # conservative fallback


# ---------------------------------------------------------------------------
# Context-length heuristic for unknown models
# ---------------------------------------------------------------------------

def estimate_ctx(parameter_size: str, file_size_bytes: int) -> int:
    """Pick a reasonable default context length for a model we haven't seen."""
    try:
        num = float(parameter_size.upper().replace("B", "").strip())
        if num >= 25:
            return 16384
        if num >= 5:
            return 8192
        return 4096
    except (ValueError, AttributeError):
        pass
    size_gb = file_size_bytes / (1024 ** 3)
    if size_gb >= 25:
        return 16384
    if size_gb >= 3:
        return 8192
    return 4096


# ---------------------------------------------------------------------------
# Vision / non-tool patterns (mirrored from models.py to avoid circular import)
# ---------------------------------------------------------------------------

_VISION_PATTERNS = frozenset({"vision", "moondream", "llava", "bakllava"})


def _is_tool_capable(name: str) -> bool:
    return not any(p in name.lower() for p in _VISION_PATTERNS)


# ---------------------------------------------------------------------------
# Description helpers
# ---------------------------------------------------------------------------

def _metadata_description(name: str, param: str, family: str, quant: str) -> str:
    """Derive a short description from model metadata without calling a model."""
    lo = name.lower()
    parts: list[str] = []

    # Size label
    size_label = f"{param} parameter" if param else ""

    # Specialisation
    if any(k in lo for k in ("coder", "code", "deepseek-coder")):
        role = "coding and structured output"
    elif any(k in lo for k in ("vision", "llava", "moondream")):
        role = "image understanding and visual tasks"
    elif any(k in lo for k in ("embed", "nomic")):
        role = "text embeddings and semantic search"
    elif any(k in lo for k in ("math", "qwq", "r1")):
        role = "mathematical reasoning and analysis"
    else:
        role = "general reasoning, writing, and analysis"

    # Quantisation note
    quant_note = f"{quant} quantisation" if quant else ""

    if size_label and quant_note:
        parts.append(f"{size_label} model ({quant_note}) suited for {role}.")
    elif size_label:
        parts.append(f"{size_label} model suited for {role}.")
    else:
        parts.append(f"Model suited for {role}.")

    if family:
        parts.append(f"Family: {family}.")

    return " ".join(parts)


def _restore_cached_descriptions(models: dict[str, dict]) -> None:
    """Copy any descriptions stored in the on-disk cache into *models*."""
    try:
        if SURVEY_PATH.exists():
            old = json.loads(SURVEY_PATH.read_text())
            for name, info in old.get("models", {}).items():
                if name in models and "description" in info:
                    models[name]["description"] = info["description"]
    except Exception:
        pass


async def _generate_descriptions(
    client: ollama.AsyncClient,
    models: dict[str, dict],
    log: Callable,
) -> None:
    """Ask each model to describe itself in a short paragraph.

    Each model is loaded briefly, asked to self-describe, then unloaded.
    Skips models that already have a description (preserved from cache).
    """
    pending = [n for n in models if "description" not in models[n]]
    if not pending:
        log("[cyan]Survey[/cyan] all model descriptions already cached")
        return

    log(f"[cyan]Survey[/cyan] generating self-descriptions for {len(pending)} model(s)…")

    for name in pending:
        info = models[name]
        param = info.get("parameter_size", "")
        family = info.get("family", "")
        quant = info.get("quantization", "")

        prompt = (
            "Describe yourself in one short paragraph (3-5 sentences). "
            "Cover: what kind of model you are, your primary strengths, "
            "the tasks you excel at, and any notable limitations or trade-offs. "
            "Be specific and honest. Reply with only the paragraph — no preamble, no headers."
        )
        desc = ""
        try:
            resp = await client.chat(
                model=name,
                messages=[{"role": "user", "content": prompt}],
                options={"num_ctx": 2048},
                keep_alive=0,  # unload immediately after
            )
            desc = (resp.message.content or "").strip()
            if desc:
                log(f"[cyan]Survey[/cyan] self-described {name}")
            else:
                log(f"[yellow]Survey[/yellow] empty description from {name} — using fallback")
        except Exception as exc:
            log(f"[yellow]Survey[/yellow] self-description failed for {name} ({exc}) — using fallback")

        if not desc:
            desc = _metadata_description(name, param, family, quant)

        models[name]["description"] = desc



# ---------------------------------------------------------------------------
# Full survey
# ---------------------------------------------------------------------------

async def survey_models(
    ctx_overrides: dict[str, int] | None = None,
    on_progress: Callable[[str], None] | None = None,
    on_model_done: Callable[[str, float, int], None] | None = None,
) -> dict:
    """
    on_model_done(name, size_gb, ctx): called as each model is measured.
    Useful for updating a live UI (e.g. StartupDialog) as results arrive.
    """
    """
    Measure the RAM footprint of every installed Ollama model.

    Process (per model):
      1. Load the model with the configured ``num_ctx``
      2. Read actual memory consumption from ``ollama ps``
      3. Unload the model

    Parameters
    ----------
    ctx_overrides : optional dict mapping model names to explicit context sizes
    on_progress   : optional callback for human-readable progress messages

    Returns
    -------
    dict with keys ``system_ram_gb``, ``models``, ``timestamp``
    """
    client = ollama.AsyncClient(host=_HOST)
    ctx_map = dict(ctx_overrides or {})
    log = on_progress or (lambda _: None)

    ram_gb = _get_system_ram_gb()
    log(f"[cyan]Survey[/cyan] system RAM: {ram_gb:.1f} GB")

    # ── List installed models ────────────────────────────────────────────────
    response = await client.list()
    model_list = response.models
    total = len(model_list)
    log(f"[cyan]Survey[/cyan] found {total} installed model(s)")

    if total == 0:
        result = {
            "system_ram_gb": round(ram_gb, 2),
            "models": {},
            "timestamp": datetime.now().isoformat(),
        }
        SURVEY_PATH.parent.mkdir(parents=True, exist_ok=True)
        SURVEY_PATH.write_text(json.dumps(result, indent=2))
        return result

    # ── Gather static metadata (no loading required) ─────────────────────────
    model_meta: dict[str, dict] = {}
    for m in model_list:
        name = m.model
        try:
            info = await client.show(name)
            det = info.details if hasattr(info, "details") else None
            model_meta[name] = {
                "family": getattr(det, "family", "") if det else "",
                "parameter_size": getattr(det, "parameter_size", "") if det else "",
                "quantization": getattr(det, "quantization_level", "") if det else "",
                "file_size_bytes": m.size,
            }
        except Exception:
            model_meta[name] = {
                "family": "",
                "parameter_size": "",
                "quantization": "",
                "file_size_bytes": m.size,
            }

    # Fill in context sizes for models without explicit overrides
    for name, meta in model_meta.items():
        if name not in ctx_map:
            ctx_map[name] = estimate_ctx(
                meta["parameter_size"], meta["file_size_bytes"]
            )

    # ── Unload everything currently in memory ────────────────────────────────
    log("[cyan]Survey[/cyan] unloading all models before measurement...")
    try:
        ps = await client.ps()
        for running in ps.models:
            try:
                await client.generate(
                    model=running.model, prompt=" ", keep_alive=0, stream=False,
                )
            except Exception:
                pass
        if ps.models:
            await asyncio.sleep(2)
    except Exception:
        pass

    # ── Pre-load cached descriptions so we skip re-asking ────────────────────
    cached_descriptions: dict[str, str] = {}
    try:
        if SURVEY_PATH.exists():
            old = json.loads(SURVEY_PATH.read_text())
            for n, info in old.get("models", {}).items():
                if "description" in info:
                    cached_descriptions[n] = info["description"]
    except Exception:
        pass

    _SELF_DESCRIBE_PROMPT = (
        "Describe yourself in one short paragraph (3-5 sentences). "
        "Cover: what kind of model you are, your primary strengths, "
        "the tasks you excel at, and any notable limitations or trade-offs. "
        "Be specific and honest. Reply with only the paragraph — no preamble, no headers."
    )

    # ── Measure each model one-by-one ────────────────────────────────────────
    models: dict[str, dict] = {}

    for i, m in enumerate(model_list, 1):
        name = m.model
        ctx = ctx_map.get(name, 8192)
        meta = model_meta.get(name, {})
        log(f"[cyan]Survey[/cyan] [{i}/{total}] loading {name} (ctx={ctx})...")

        try:
            # Load with configured context
            await client.chat(
                model=name,
                messages=[{"role": "user", "content": "Hi"}],
                options={"num_ctx": ctx},
                keep_alive=-1,
            )
            await asyncio.sleep(1)  # let Ollama settle memory reporting

            # Read memory from ps
            ps = await client.ps()
            size_gb = None
            for running in ps.models:
                if running.model == name:
                    size_gb = round(running.size / (1024 ** 3), 2)
                    break

            if size_gb is not None:
                models[name] = {
                    "size_gb": size_gb,
                    "ctx": ctx,
                    "family": meta.get("family", ""),
                    "parameter_size": meta.get("parameter_size", ""),
                    "quantization": meta.get("quantization", ""),
                }
                log(f"[green]Survey[/green] {name} -> {size_gb:.2f} GB")
            else:
                file_gb = round(m.size / (1024 ** 3), 2)
                models[name] = {
                    "size_gb": file_gb,
                    "ctx": ctx,
                    "family": meta.get("family", ""),
                    "parameter_size": meta.get("parameter_size", ""),
                    "quantization": meta.get("quantization", ""),
                }
                log(
                    f"[yellow]Survey[/yellow] {name} -> {file_gb:.2f} GB "
                    f"(file-size estimate, ps read failed)"
                )

            # ── Self-description while model is still loaded ──────────────
            if name in cached_descriptions:
                models[name]["description"] = cached_descriptions[name]
                log(f"[cyan]Survey[/cyan] {name} description from cache")
            else:
                try:
                    resp = await client.chat(
                        model=name,
                        messages=[{"role": "user", "content": _SELF_DESCRIBE_PROMPT}],
                        options={"num_ctx": 2048},
                        keep_alive=-1,
                    )
                    desc = (resp.message.content or "").strip()
                    if desc:
                        models[name]["description"] = desc
                        log(f"[cyan]Survey[/cyan] {name} self-described")
                    else:
                        raise ValueError("empty response")
                except Exception as desc_exc:
                    models[name]["description"] = _metadata_description(
                        name,
                        meta.get("parameter_size", ""),
                        meta.get("family", ""),
                        meta.get("quantization", ""),
                    )
                    log(f"[yellow]Survey[/yellow] {name} description fallback ({desc_exc})")

            if on_model_done:
                on_model_done(name, models[name]["size_gb"], ctx)

            # Unload before measuring the next model
            try:
                await client.generate(model=name, prompt=" ", keep_alive=0, stream=False)
                await asyncio.sleep(1)
            except Exception:
                pass

        except Exception as exc:
            file_gb = round(m.size / (1024 ** 3), 2)
            models[name] = {
                "size_gb": file_gb,
                "ctx": ctx,
                "family": meta.get("family", ""),
                "parameter_size": meta.get("parameter_size", ""),
                "quantization": meta.get("quantization", ""),
                "description": cached_descriptions.get(name) or _metadata_description(
                    name,
                    meta.get("parameter_size", ""),
                    meta.get("family", ""),
                    meta.get("quantization", ""),
                ),
            }
            log(f"[red]Survey[/red] {name} failed ({exc}), using file-size estimate {file_gb:.2f} GB")
            if on_model_done:
                on_model_done(name, models[name]["size_gb"], ctx)

    # ── Persist ──────────────────────────────────────────────────────────────
    result = {
        "system_ram_gb": round(ram_gb, 2),
        "models": models,
        "timestamp": datetime.now().isoformat(),
    }
    SURVEY_PATH.parent.mkdir(parents=True, exist_ok=True)
    SURVEY_PATH.write_text(json.dumps(result, indent=2))
    log(f"[green]Survey[/green] complete — {len(models)} model(s) saved")
    return result


# ---------------------------------------------------------------------------
# Load / ensure
# ---------------------------------------------------------------------------

def load_survey() -> dict | None:
    """Load cached survey from disk.  Returns *None* if none exists."""
    try:
        if SURVEY_PATH.exists():
            data = json.loads(SURVEY_PATH.read_text())
            if data.get("models"):
                return data
    except (json.JSONDecodeError, OSError):
        pass
    return None


async def ensure_survey(
    ctx_overrides: dict[str, int] | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> dict:
    """Return cached survey, or run a fresh one if no cache exists."""
    cached = load_survey()
    if cached:
        return cached
    return await survey_models(ctx_overrides=ctx_overrides, on_progress=on_progress)
