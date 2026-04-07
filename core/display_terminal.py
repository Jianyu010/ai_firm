"""
Rich-based live display — height-constrained to fit the terminal window.

Layout (top to bottom, fixed allocations):
  Header rule          : 1 line
  Manager panel        : MANAGER_H lines
  Rejector panel       : REJECTOR_H lines (hidden when empty)
  Middle row           : remaining lines
    └─ Recruiter sidebar (38 cols wide, hire/fire only)
    └─ Worker area
         ≤ 2 workers  → full panels with fixed-header + scrolling body
         > 2 workers  → compact one-line-per-worker list
  Gate panel           : GATE_H lines (hidden when empty)
  Summarizer panel     : SUMMARIZER_H lines
"""

import threading
from datetime import datetime
from typing import Literal

from rich.columns import Columns
from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.rule import Rule
from rich.text import Text
from rich import box

from core import logger as disk_log

_console = Console()

# Fixed row budgets (including panel borders = 2 rows overhead each)
MANAGER_H    = 10
REJECTOR_H   = 8
GATE_H       = 3
SUMMARIZER_H = 8
HEADER_H     = 1
COMPACT_THRESHOLD = 4   # workers above this count → compact list


def _now() -> str:
    return datetime.now().strftime("%H:%M:%S")


# ─────────────────────────────────────────────────────────────────────────────
# Agent pane
# ─────────────────────────────────────────────────────────────────────────────

class _AgentPane:
    MAX_STORED = 200   # lines kept in memory (not displayed — display height is dynamic)

    def __init__(self, role: dict):
        self.role     = role
        self.role_id  = role["role_id"]
        self.title    = role["title"]
        self.model    = role["model"]
        self.deps     = role.get("receives_from") or []
        if isinstance(self.deps, str):
            self.deps = [self.deps]
        self.lines: list[str] = []
        self.status:  str = "RUNNING"

    def append(self, text: str) -> None:
        self.lines.extend(text.splitlines())
        if len(self.lines) > self.MAX_STORED:
            self.lines = self.lines[-self.MAX_STORED:]

    # Fixed-header full panel — both body content and panel height are explicit
    def render(self, panel_height: int = 8) -> Panel:
        status_color = {
            "RUNNING": "yellow", "DONE": "green",
            "FAILED": "red",     "REVISION": "cyan",
        }.get(self.status, "white")

        dep_str = ("← " + ", ".join(self.deps)) if self.deps else ""

        # Fixed subtitle line: model  deps  status
        subtitle_parts = [f"[dim]{self.model}[/dim]"]
        if dep_str:
            subtitle_parts.append(f"[dim]{dep_str}[/dim]")
        subtitle_parts.append(f"[{status_color}]{self.status}[/{status_color}]")
        subtitle = "  ".join(subtitle_parts)

        body_lines = max(2, panel_height - 2)   # panel border = 2 rows
        body = "\n".join(self.lines[-body_lines:]) if self.lines else "[dim]waiting...[/dim]"

        return Panel(
            body,
            title=f"[bold]{self.title}[/bold]",
            subtitle=subtitle,
            border_style=status_color,
            box=box.ROUNDED,
            padding=(0, 1),
            height=panel_height,
        )

    # One-line compact representation for crowded layouts
    def render_compact(self) -> str:
        status_color = {
            "RUNNING": "yellow", "DONE": "green",
            "FAILED": "red",     "REVISION": "cyan",
        }.get(self.status, "white")
        dep_str = ("← " + ", ".join(self.deps)) if self.deps else ""
        last = self.lines[-1][:60].strip() if self.lines else "waiting..."
        return (
            f"[{status_color}]{self.status:<8}[/{status_color}] "
            f"[bold]{self.role_id}[/bold]  "
            f"[dim]{self.model}[/dim]  "
            f"{dep_str}  [dim]{last}[/dim]"
        )


# ─────────────────────────────────────────────────────────────────────────────
# Main display class
# ─────────────────────────────────────────────────────────────────────────────

class FirmDisplay:
    def __init__(self):
        self._agents:           dict[str, _AgentPane] = {}
        self._recruiter_lines:  list[str] = []
        self._event_lines:      list[str] = []
        self._summarizer_status: str = ""
        self._task:             str = ""
        self._live:             Live | None = None
        self._lock             = threading.Lock()
        self._gate_line:        str = ""
        self._manager_lines:    list[str] = []
        self._manager_mode:     str = "PLANNING"
        self._rejector_lines:   list[str] = []

    # ── Lifecycle ────────────────────────────────────────────────────────────

    def start(self, task: str) -> None:
        self._task = task
        self._live = Live(
            self._render(),
            console=_console,
            refresh_per_second=4,
            vertical_overflow="crop",   # never let content escape the terminal
        )
        self._live.start()

    def stop(self) -> None:
        if self._live:
            self._live.update(self._render())
            self._live.stop()

    def _refresh(self) -> None:
        if self._live:
            self._live.update(self._render())

    # ── Agent panels ─────────────────────────────────────────────────────────

    def add_agent(self, role: dict) -> None:
        with self._lock:
            self._agents[role["role_id"]] = _AgentPane(role)
            disk_log.log_hire(role["role_id"], role["title"], role["model"])
            self._recruiter_lines.append(f"[{_now()}] [green]HIRED[/green]  {role['role_id']}")
            self._recruiter_lines = self._recruiter_lines[-30:]
        self._refresh()

    def append_agent(self, role_id: str, text: str) -> None:
        with self._lock:
            if role_id in self._agents:
                self._agents[role_id].append(text)
        self._refresh()

    def set_agent_status(self, role_id: str, status: str) -> None:
        with self._lock:
            if role_id in self._agents:
                self._agents[role_id].status = status
        self._refresh()

    def close_agent(
        self,
        role_id: str,
        role: dict,
        output: str,
        sandbox_result: dict | None = None,
        status: Literal["DONE", "FAILED", "REVISION"] = "DONE",
    ) -> None:
        with self._lock:
            save_path = disk_log.save_agent(role, output, sandbox_result)
            if status == "DONE":
                disk_log.log_complete(role_id)
                color, label = "green", "DONE"
            else:
                disk_log.log_fire(role_id, status)
                color, label = "red", status
            self._recruiter_lines.append(
                f"[{_now()}] [{color}]{label}[/{color}]  {role_id} → {save_path.parent.name}"
            )
            self._recruiter_lines = self._recruiter_lines[-30:]
            self._agents.pop(role_id, None)
        self._refresh()

    # ── Golden team updates ──────────────────────────────────────────────────

    def log_recruiter(self, message: str) -> None:
        with self._lock:
            self._recruiter_lines.append(f"[{_now()}] {message}")
            self._recruiter_lines = self._recruiter_lines[-30:]
        self._refresh()

    def set_manager(self, text: str, mode: str = "PLANNING") -> None:
        with self._lock:
            self._manager_mode = mode
            if text:
                # Always replace — new plan supersedes old content
                self._manager_lines = text.splitlines()[-120:]
        self._refresh()

    def log_rejector(self, phase: str, decision: str, feedback: str) -> None:
        color = {"APPROVED": "green", "MODIFY": "yellow", "REJECT": "red", "PASS": "dim"}.get(decision, "white")
        # Wrap long feedback across lines rather than truncating
        term_w = max(60, _console.size.width - 6)  # subtract panel borders/padding
        header = f"[{_now()}] [{color}]{decision}[/{color}] [{phase}] "
        # Split feedback into chunks that fit the panel width
        available = term_w - 22  # approx header prefix length
        lines = [feedback[i:i+available] for i in range(0, len(feedback), available)] or [""]
        with self._lock:
            self._rejector_lines.append(header + lines[0])
            for cont in lines[1:]:
                self._rejector_lines.append(" " * 22 + cont)
            self._rejector_lines = self._rejector_lines[-16:]
        self._refresh()

    def set_gate(self, decision: str, detail: str = "") -> None:
        with self._lock:
            color = {"APPROVED": "green", "NEEDS_REVISION": "cyan", "FAILED": "red"}.get(decision, "white")
            self._gate_line = f"[{_now()}] [{color}]{decision}[/{color}]  {detail[:100]}"
        self._refresh()

    def log_event(self, message: str) -> None:
        with self._lock:
            self._event_lines.append(f"[{_now()}] {message}")
            self._event_lines = self._event_lines[-80:]
        self._refresh()

    def set_summarizer(self, status: str) -> None:
        with self._lock:
            self._summarizer_status = status
        self._refresh()

    # ── Rendering ────────────────────────────────────────────────────────────

    def _render(self):
        term_h = _console.size.height

        n_agents = len(self._agents)

        # ── Manager panel height ─────────────────────────────────────────────
        # Before workers: fit content (lines + 2 border), capped at available space.
        # Once workers are active or reviewing: fixed at MANAGER_H.
        if n_agents == 0 and self._manager_mode == "PLANNING":
            fixed_below = SUMMARIZER_H + HEADER_H + 2
            if self._rejector_lines:
                fixed_below += REJECTOR_H
            if self._gate_line:
                fixed_below += GATE_H
            fixed_below += min(len(self._recruiter_lines) + 2, 6)
            available = max(MANAGER_H, term_h - fixed_below)
            content_h = len(self._manager_lines) + 2   # +2 for panel borders
            manager_h = max(MANAGER_H, min(content_h, available))
        else:
            manager_h = MANAGER_H

        # ── Middle-row height (used when workers are present) ────────────────
        # Account for every fixed panel so middle_h + everything else <= term_h
        used_h = HEADER_H + manager_h + SUMMARIZER_H
        if self._rejector_lines:
            used_h += REJECTOR_H
        if self._gate_line:
            used_h += GATE_H
        middle_h = max(5, term_h - used_h)

        parts = []

        # Header
        parts.append(Rule(f"[bold cyan]AI Firm[/bold cyan]  ·  {self._task}", style="cyan"))

        # Manager — full plan before workers, condensed tail once they're running
        _mode = self._manager_mode
        if _mode.startswith("PHASE"):
            mode_color = "green"
        else:
            mode_color = {"PLANNING": "cyan", "READY": "green", "REVIEWING": "magenta", "DELIBERATING": "blue"}.get(_mode, "white")
        body_h = manager_h - 2
        manager_body = "\n".join(self._manager_lines[-body_h:]) if self._manager_lines else "[dim]waiting...[/dim]"
        parts.append(Panel(
            manager_body,
            title=f"[bold {mode_color}]MANAGER — {self._manager_mode}[/bold {mode_color}]",
            border_style=mode_color, box=box.ROUNDED, padding=(0, 1),
            height=manager_h,
        ))

        # Rejector (only when it has entries)
        if self._rejector_lines:
            parts.append(Panel(
                "\n".join(self._rejector_lines[-(REJECTOR_H - 2):]),
                title="[bold red]REJECTOR[/bold red]",
                border_style="red", box=box.ROUNDED, padding=(0, 1),
                height=REJECTOR_H,
            ))

        # Middle row — Recruiter sidebar + worker area
        n_agents = len(self._agents)
        # Recruiter height: matches middle_h when beside workers, compact otherwise
        recruiter_h = middle_h if n_agents > 0 else min(middle_h, max(4, len(self._recruiter_lines) + 2))
        recruiter_body = "\n".join(self._recruiter_lines[-(recruiter_h - 2):]) or "[dim]Idle[/dim]"
        recruiter_panel = Panel(
            recruiter_body,
            title="[bold yellow]RECRUITER[/bold yellow]",
            border_style="yellow", box=box.ROUNDED, padding=(0, 1),
            width=38, height=recruiter_h,
        )

        if n_agents == 0:
            parts.append(recruiter_panel)
        elif n_agents <= COMPACT_THRESHOLD:
            # Workers sit side-by-side with the recruiter — all same height = middle_h
            agent_panels = [p.render(panel_height=middle_h) for p in self._agents.values()]
            parts.append(Columns([recruiter_panel, *agent_panels], expand=True))
        else:
            # Compact list — one line per worker
            compact_lines = [p.render_compact() for p in self._agents.values()]
            compact_body = "\n".join(compact_lines)
            worker_panel = Panel(
                compact_body,
                title=f"[bold]WORKERS ({n_agents})[/bold]",
                border_style="yellow", box=box.ROUNDED, padding=(0, 1),
                height=middle_h,
            )
            parts.append(Columns([recruiter_panel, worker_panel], expand=True))

        # Gate (only when populated)
        if self._gate_line:
            parts.append(Panel(
                self._gate_line,
                title="[bold]GATE[/bold]",
                border_style="magenta", box=box.ROUNDED, padding=(0, 1),
                height=GATE_H,
            ))

        # Summarizer — running event log
        body_h = SUMMARIZER_H - 2
        event_body = "\n".join(self._event_lines[-body_h:]) or "[dim]Watching...[/dim]"
        if self._summarizer_status:
            event_body += f"\n[bold yellow]{self._summarizer_status}[/bold yellow]"
        parts.append(Panel(
            event_body,
            title="[bold blue]SUMMARIZER[/bold blue]",
            border_style="blue", box=box.ROUNDED, padding=(0, 1),
            height=SUMMARIZER_H,
        ))

        return Group(*parts)


# Global singleton
ui = FirmDisplay()
