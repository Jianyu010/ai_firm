"""
core/gui.py — Qt6-based live display for AI Firm.

Drop-in replacement for core/display.py — identical public API on FirmDisplay.

Layout fix vs terminal version
───────────────────────────────
The terminal display used Rich Columns([recruiter, *workers]) which sometimes
stacked panels vertically when total width exceeded the terminal width, pushing
Gate and Summarizer off screen.  Here a QSplitter(Vertical) gives the middle
row a guaranteed pixel allocation, and a QHBoxLayout keeps recruiter and the
workers QScrollArea always side-by-side regardless of worker count.  Workers
overflow horizontally (scrollbar) — never vertically.

Requires:  pip install PySide6 qasync
"""

from __future__ import annotations

import asyncio
import html as _html
import re
from datetime import datetime
from pathlib import Path
from typing import Literal

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QCloseEvent, QIcon, QPainter, QPen, QPixmap, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QFrame, QGraphicsOpacityEffect,
    QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMainWindow,
    QPushButton, QPlainTextEdit, QScrollArea, QSizePolicy, QSpinBox,
    QSplitter, QTextEdit, QVBoxLayout, QWidget,
)

from core import logger as disk_log
from core.features import (
    mnemonic_os_enabled as get_mnemonic_os_enabled,
    web_fetch_enabled as get_web_fetch_enabled,
)


# ── Dracula-inspired dark palette ─────────────────────────────────────────────
_BG      = "#282a36"
_SURFACE = "#383a4a"
_COMMENT = "#6272a4"
_FG      = "#f8f8f2"
_CYAN    = "#8be9fd"
_GREEN   = "#50fa7b"
_YELLOW  = "#f1fa8c"
_RED     = "#ff5555"
_MAGENTA = "#ff79c6"
_BLUE    = "#bd93f9"
_ORANGE  = "#ffb86c"

_STATUS_COLORS = {
    "RUNNING":  _YELLOW,
    "DONE":     _GREEN,
    "FAILED":   _RED,
    "REVISION": _CYAN,
}

_DECISION_COLORS = {
    "APPROVED":       _GREEN,
    "NEEDS_REVISION": _CYAN,
    "PHASE_COMPLETE": _BLUE,
    "FAILED":         _RED,
}

_MODE_COLORS = {
    "PLANNING":     _CYAN,
    "DELIBERATING": _BLUE,
    "REVIEWING":    _MAGENTA,
    "READY":        _GREEN,
}


# ── Rich → HTML ───────────────────────────────────────────────────────────────
_RICH_PALETTE = {
    "green": _GREEN, "red": _RED, "cyan": _CYAN,
    "yellow": _YELLOW, "blue": _BLUE, "magenta": _MAGENTA,
    "dim": _COMMENT, "white": _FG, "orange": _ORANGE,
}
_LEFTOVER_TAG = re.compile(r"\[[^\]]*\]")


def _rich_to_html(text: str) -> str:
    """Convert Rich markup tags to HTML spans for display in QTextEdit."""
    s = _html.escape(text)
    for name, hex_val in _RICH_PALETTE.items():
        # [bold color]…[/bold color]
        s = re.sub(
            rf"\[bold {re.escape(name)}\](.*?)\[/bold {re.escape(name)}\]",
            rf'<b><span style="color:{hex_val}">\1</span></b>',
            s, flags=re.DOTALL,
        )
        # [color]…[/color]
        s = re.sub(
            rf"\[{re.escape(name)}\](.*?)\[/{re.escape(name)}\]",
            rf'<span style="color:{hex_val}">\1</span>',
            s, flags=re.DOTALL,
        )
    s = re.sub(r"\[bold\](.*?)\[/bold\]", r"<b>\1</b>", s, flags=re.DOTALL)
    s = re.sub(
        r"\[dim\](.*?)\[/dim\]",
        rf'<span style="color:{_COMMENT}">\1</span>',
        s, flags=re.DOTALL,
    )
    return _LEFTOVER_TAG.sub("", s)


def _now() -> str:
    return datetime.now().strftime("%H:%M:%S")


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_globe_icon(color: str, size: int = 18) -> QIcon:
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(QColor(color))
    pen.setWidth(2)
    painter.setPen(pen)

    margin = 2
    diameter = size - margin * 2
    painter.drawEllipse(margin, margin, diameter, diameter)

    cx = size / 2
    top = margin + 1
    bottom = size - margin - 1
    left = margin + 1
    right = size - margin - 1

    painter.drawLine(int(cx), top, int(cx), bottom)
    painter.drawLine(left, int(size * 0.36), right, int(size * 0.36))
    painter.drawLine(left, int(size * 0.64), right, int(size * 0.64))

    painter.drawArc(margin + 2, margin, diameter - 4, diameter, 16 * 70, 16 * 220)
    painter.drawArc(margin + 2, margin, diameter - 4, diameter, -16 * 110, 16 * 220)
    painter.end()
    return QIcon(pixmap)


def _make_bookshelf_icon(color: str, size: int = 18) -> QIcon:
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(QColor(color))
    pen.setWidth(2)
    painter.setPen(pen)

    left = 3
    right = size - 3
    top = 3
    bottom = size - 3

    painter.drawLine(left, bottom, right, bottom)
    painter.drawLine(left, top, left, bottom)
    painter.drawLine(right, top + 1, right, bottom)
    painter.drawLine(left + 2, int(size * 0.56), right - 2, int(size * 0.56))

    painter.drawLine(left + 3, top + 1, left + 5, bottom - 3)
    painter.drawLine(left + 7, top + 2, left + 9, int(size * 0.56) - 2)
    painter.drawLine(int(size * 0.58), top + 1, int(size * 0.58), bottom - 3)
    painter.drawLine(int(size * 0.72), top + 2, int(size * 0.78), int(size * 0.56) - 2)
    painter.drawLine(int(size * 0.68), int(size * 0.56) + 2, int(size * 0.74), bottom - 2)
    painter.end()
    return QIcon(pixmap)

def _group_style(border: str, title: str) -> str:
    """Return a stylesheet string for a QGroupBox with a coloured border."""
    return (
        f"QGroupBox {{"
        f"  border: 2px solid {border};"
        f"  border-radius: 6px;"
        f"  margin-top: 22px;"
        f"  padding: 4px;"
        f"  background-color: {_SURFACE};"
        f"}}"
        f"QGroupBox::title {{"
        f"  subcontrol-origin: margin;"
        f"  left: 12px;"
        f"  padding: 2px 6px;"
        f"  color: {title};"
        f"  font-weight: bold;"
        f"  font-size: 13px;"
        f"}}"
    )


def _append_html(edit: QTextEdit, html_line: str) -> None:
    """Append one HTML line to a QTextEdit and auto-scroll to bottom."""
    cursor = edit.textCursor()
    cursor.movePosition(QTextCursor.MoveOperation.End)
    edit.setTextCursor(cursor)
    edit.insertHtml(html_line + "<br>")
    sb = edit.verticalScrollBar()
    sb.setValue(sb.maximum())


# ── Global application stylesheet ─────────────────────────────────────────────
APP_STYLE = f"""
QWidget {{
    background-color: {_BG};
    color: {_FG};
    font-family: "Menlo", "SF Mono", "Consolas", "Courier New", monospace;
    font-size: 12px;
}}
QMainWindow, QDialog {{
    background-color: {_BG};
}}
QTextEdit, QPlainTextEdit {{
    background-color: {_BG};
    border: none;
    color: {_FG};
    selection-background-color: {_COMMENT};
}}
QLineEdit {{
    background-color: {_SURFACE};
    border: 1px solid {_COMMENT};
    border-radius: 4px;
    padding: 5px 8px;
    color: {_FG};
}}
QSpinBox {{
    background-color: {_SURFACE};
    border: 1px solid {_COMMENT};
    border-radius: 4px;
    padding: 4px 6px;
    color: {_FG};
}}
QSpinBox::up-button, QSpinBox::down-button {{
    width: 16px;
    background: {_COMMENT};
    border-radius: 2px;
}}
QScrollArea {{
    border: none;
    background-color: {_BG};
}}
QScrollBar:vertical {{
    background: {_BG};
    width: 7px;
    margin: 0;
}}
QScrollBar::handle:vertical {{
    background: {_COMMENT};
    border-radius: 3px;
    min-height: 20px;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar:horizontal {{
    background: {_BG};
    height: 7px;
    margin: 0;
}}
QScrollBar::handle:horizontal {{
    background: {_COMMENT};
    border-radius: 3px;
    min-width: 20px;
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
QSplitter::handle:vertical   {{ background: {_COMMENT}; height: 2px; }}
QSplitter::handle:horizontal {{ background: {_COMMENT}; width:  2px; }}
QPushButton {{
    background-color: {_SURFACE};
    border: 1px solid {_COMMENT};
    border-radius: 4px;
    padding: 6px 16px;
    color: {_FG};
}}
QPushButton:hover   {{ background-color: {_COMMENT}; }}
QPushButton:pressed {{ background-color: {_BLUE}; color: {_BG}; }}
QLabel {{ background: transparent; }}
"""


# ── WorkerCard ────────────────────────────────────────────────────────────────

class WorkerCard(QFrame):
    """
    A self-contained panel for one hired agent.

    Width: minimum 290 px, grows to fill available horizontal space.
    Height: always matches the middle splitter band — set by the parent layout.
    Cards overflow horizontally into a QScrollArea, never vertically.
    """

    MIN_W = 290

    def __init__(self, role: dict, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.role_id = role["role_id"]

        self.setMinimumWidth(self.MIN_W)
        # Expand both directions: width fills available space; height fills the
        # middle splitter band so Gate/Summarizer are never pushed off screen.
        self.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Expanding,
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(3)

        # Title row: role name + status badge (always on the same line)
        title_row = QHBoxLayout()
        title_row.setSpacing(6)

        self._title_lbl = QLabel(_html.escape(role["title"]))
        self._title_lbl.setStyleSheet(
            f"color: {_FG}; font-weight: bold; font-size: 13px;")
        self._title_lbl.setWordWrap(True)

        self._badge = QLabel("RUNNING")
        self._badge.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._badge.setMinimumWidth(66)
        self._badge.setStyleSheet(
            f"color: {_YELLOW}; font-weight: bold; font-size: 11px;")

        title_row.addWidget(self._title_lbl, 1)
        title_row.addWidget(self._badge)
        layout.addLayout(title_row)

        # Subtitle: model + upstream dependencies
        deps = role.get("receives_from") or []
        if isinstance(deps, str):
            deps = [deps]
        dep_str = f"  ← {', '.join(deps)}" if deps else ""
        sub = QLabel(
            f'<span style="color:{_COMMENT}">'
            f'{_html.escape(role["model"])}{_html.escape(dep_str)}</span>'
        )
        sub.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(sub)

        # Log area — takes all remaining vertical space inside the card
        self._log = QTextEdit()
        self._log.setReadOnly(True)
        self._log.setPlaceholderText("waiting…")
        layout.addWidget(self._log, 1)

        self._set_border("RUNNING")

    # ── Public ────────────────────────────────────────────────────────────────

    def append_text(self, text: str) -> None:
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            _append_html(self._log, _rich_to_html(line))

    def set_status(self, status: str) -> None:
        color = _STATUS_COLORS.get(status, _FG)
        self._badge.setText(status)
        self._badge.setStyleSheet(
            f"color: {color}; font-weight: bold; font-size: 11px;")
        self._set_border(status)

    # ── Internal ──────────────────────────────────────────────────────────────

    def _set_border(self, status: str) -> None:
        color = _STATUS_COLORS.get(status, _COMMENT)
        self.setStyleSheet(
            f"WorkerCard {{"
            f"  border: 2px solid {color};"
            f"  border-radius: 8px;"
            f"  background-color: {_SURFACE};"
            f"}}"
        )


# ── FirmWindow ────────────────────────────────────────────────────────────────

class FirmWindow(QMainWindow):
    """
    Main monitoring window — the 'trading floor'.

    Vertical layout (three splitter bands, all always visible):
    ┌─ Header ──────────────────────────────────────────────────┐
    ├─ TOP band ────────────────────────────────────────────────┤
    │  Manager panel  (plain text, scrollable)                  │
    │  Rejector panel (hidden until first entry)                │
    ├─ MIDDLE band ─────────────────────────────────────────────┤
    │  [Recruiter sidebar | Workers horizontal scroll area]     │
    │   fixed 255 px       cards expand & scroll sideways       │
    ├─ BOTTOM band ─────────────────────────────────────────────┤
    │  Gate bar           (hidden until first decision)         │
    │  Event / Summarizer log                                   │
    │  Input bar          (always visible)                      │
    └───────────────────────────────────────────────────────────┘

    The splitter bands have setChildrenCollapsible(False) so every section
    always occupies at least its minimum height — Gate and Summarizer can never
    be pushed off screen regardless of how many worker cards are open.
    """

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("AI Firm")
        self.resize(1440, 920)
        self.setMinimumSize(960, 640)

        self._cards: dict[str, WorkerCard] = {}
        self._send_callback = None   # injected by FirmDisplay
        self._build_mode: bool = False
        self._workspace: str = ""
        self._build_ui()

    # ── Build ─────────────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(8, 6, 8, 8)
        root_layout.setSpacing(5)

        # Header bar ──────────────────────────────────────────────────────────
        self._header = QLabel("AI Firm")
        self._header.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._header.setStyleSheet(
            f"color: {_CYAN}; font-size: 15px; font-weight: bold;"
            f" padding: 4px 0; border-bottom: 1px solid {_COMMENT};"
        )
        root_layout.addWidget(self._header)

        # Git alert banner (hidden by default) ────────────────────────────────
        self._git_banner = QFrame()
        self._git_banner.setStyleSheet(
            f"QFrame {{ background-color: {_SURFACE}; border: 1px solid {_YELLOW};"
            f" border-radius: 4px; padding: 4px; }}"
        )
        git_layout = QHBoxLayout(self._git_banner)
        git_layout.setContentsMargins(6, 4, 6, 4)
        git_layout.setSpacing(6)
        self._git_alert_label = QLabel("")
        self._git_alert_label.setStyleSheet(f"color: {_YELLOW};")
        self._git_alert_label.setWordWrap(True)
        self._git_url_edit = QLineEdit()
        self._git_url_edit.setPlaceholderText("https://github.com/user/repo.git")
        self._git_url_edit.setFixedWidth(280)
        self._git_connect_btn = QPushButton("✓")
        self._git_connect_btn.setToolTip("Connect GitHub repository")
        self._git_connect_btn.setFixedWidth(32)
        self._git_connect_btn.clicked.connect(self._on_git_connect)
        self._git_dismiss_btn = QPushButton("✕")
        self._git_dismiss_btn.setToolTip("Dismiss")
        self._git_dismiss_btn.setFixedWidth(32)
        self._git_dismiss_btn.clicked.connect(self.hide_git_alert)
        git_layout.addWidget(self._git_alert_label, 1)
        git_layout.addWidget(self._git_url_edit)
        git_layout.addWidget(self._git_connect_btn)
        git_layout.addWidget(self._git_dismiss_btn)
        self._git_banner.setVisible(False)
        root_layout.addWidget(self._git_banner)

        # Vertical splitter — three fixed bands ───────────────────────────────
        vsplit = QSplitter(Qt.Orientation.Vertical)
        vsplit.setChildrenCollapsible(False)   # ← key: all bands always visible
        root_layout.addWidget(vsplit, 1)

        vsplit.addWidget(self._build_top_band())
        vsplit.addWidget(self._build_middle_band())
        vsplit.addWidget(self._build_bottom_band())

        # Initial size ratios: top 28 %, middle 44 %, bottom 28 %
        total = 920 - 30   # approx usable height
        vsplit.setSizes([int(total * 0.28), int(total * 0.44), int(total * 0.28)])

    # ── Band builders ─────────────────────────────────────────────────────────

    def _build_top_band(self) -> QWidget:
        w = QWidget()
        w.setMinimumHeight(120)
        layout = QVBoxLayout(w)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        # Manager group (plain text — LLM plan has no Rich markup)
        self._manager_box = QGroupBox("MANAGER — PLANNING")
        self._manager_box.setStyleSheet(_group_style(_CYAN, _CYAN))
        mgr_inner = QVBoxLayout(self._manager_box)
        mgr_inner.setContentsMargins(4, 4, 4, 4)
        self._manager_edit = QPlainTextEdit()
        self._manager_edit.setReadOnly(True)
        self._manager_edit.setPlaceholderText("Manager is thinking…")
        mgr_inner.addWidget(self._manager_edit)
        layout.addWidget(self._manager_box, 1)

        # Rejector group (hidden until first entry, capped height)
        self._rejector_box = QGroupBox("REJECTOR")
        self._rejector_box.setStyleSheet(_group_style(_RED, _RED))
        self._rejector_box.setMaximumHeight(145)
        self._rejector_box.setMinimumHeight(80)
        rej_inner = QVBoxLayout(self._rejector_box)
        rej_inner.setContentsMargins(4, 4, 4, 4)
        self._rejector_edit = QTextEdit()
        self._rejector_edit.setReadOnly(True)
        rej_inner.addWidget(self._rejector_edit)
        self._rejector_box.setVisible(False)
        layout.addWidget(self._rejector_box)

        return w

    def _build_middle_band(self) -> QWidget:
        """
        Horizontal band: recruiter sidebar (fixed width) + workers scroll area.

        The workers area scrolls horizontally when cards overflow — they never
        wrap vertically.  This prevents the layout collapse seen in the terminal
        version where Rich Columns fell back to vertical stacking.
        """
        w = QWidget()
        w.setMinimumHeight(160)
        layout = QHBoxLayout(w)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)

        # Recruiter sidebar — fixed 255 px, full height of this band
        self._recruiter_box = QGroupBox("RECRUITER")
        self._recruiter_box.setStyleSheet(_group_style(_YELLOW, _YELLOW))
        self._recruiter_box.setFixedWidth(255)
        rec_inner = QVBoxLayout(self._recruiter_box)
        rec_inner.setContentsMargins(4, 4, 4, 4)
        self._recruiter_edit = QTextEdit()
        self._recruiter_edit.setReadOnly(True)
        rec_inner.addWidget(self._recruiter_edit)
        layout.addWidget(self._recruiter_box)

        # Workers scroll area — takes all remaining horizontal space
        # Horizontal overflow → scrollbar.  No vertical overflow possible.
        self._workers_scroll = QScrollArea()
        self._workers_scroll.setWidgetResizable(True)
        self._workers_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._workers_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._workers_container = QWidget()
        self._workers_container.setSizePolicy(
            QSizePolicy.Policy.Preferred,    # never smaller than card min-widths
            QSizePolicy.Policy.Expanding,    # always fill band height
        )
        self._workers_layout = QHBoxLayout(self._workers_container)
        self._workers_layout.setContentsMargins(0, 0, 0, 0)
        self._workers_layout.setSpacing(5)
        self._workers_layout.addStretch()   # cards left-aligned; stretch fills gap

        self._workers_scroll.setWidget(self._workers_container)
        layout.addWidget(self._workers_scroll, 1)

        return w

    def _build_bottom_band(self) -> QWidget:
        """Gate bar + event log + input bar — always visible at the bottom of the window."""
        w = QWidget()
        w.setMinimumHeight(100)
        layout = QVBoxLayout(w)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        # Gate bar — hidden until first gate decision
        self._gate_label = QLabel()
        self._gate_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._gate_label.setStyleSheet(
            f"color: {_MAGENTA}; padding: 3px 10px;"
            f" border: 1px solid {_MAGENTA}; border-radius: 4px;"
        )
        self._gate_label.setMaximumHeight(32)
        self._gate_label.setVisible(False)
        layout.addWidget(self._gate_label)

        # Summarizer / event log
        self._event_box = QGroupBox("SUMMARIZER — events")
        self._event_box.setStyleSheet(_group_style(_BLUE, _BLUE))
        ev_inner = QVBoxLayout(self._event_box)
        ev_inner.setContentsMargins(4, 4, 4, 4)
        self._event_edit = QTextEdit()
        self._event_edit.setReadOnly(True)
        ev_inner.addWidget(self._event_edit)
        layout.addWidget(self._event_box, 1)

        # Input bar — always visible; sends messages to the conversation loop
        input_row = QHBoxLayout()
        input_row.setSpacing(6)
        self._input_line = QLineEdit()
        self._input_line.setPlaceholderText(
            "Ask a question, describe a task, or say 'build it'…")
        self._input_line.returnPressed.connect(self._on_send)
        self._input_line.setFixedHeight(34)
        self._send_btn = QPushButton("Send")
        self._send_btn.setFixedHeight(34)
        self._send_btn.setFixedWidth(72)
        self._send_btn.clicked.connect(self._on_send)

        input_row.addWidget(self._input_line, 1)
        input_row.addWidget(self._send_btn)
        layout.addLayout(input_row)

        return w

    def _on_send(self) -> None:
        text = self._input_line.text().strip()
        if not text:
            return
        # Workstream 4B: In BUILD mode, inject as user directive instead of queuing
        if self._build_mode:
            from core import firm_memory as _fm
            try:
                _fm.inject_user_directive(text)
            except Exception:
                pass
            self._input_line.clear()
            self._event_box.setTitle("SUMMARIZER — Directive noted")
            _append_html(
                self._event_edit,
                f'<span style="color:{_GREEN}; font-style:italic;">'
                f'Directive noted — Manager picks it up at next cycle</span>'
            )
            return
        if self._send_callback is not None:
            self._input_line.clear()
            self._send_callback(text)

    def set_input_enabled(self, enabled: bool) -> None:
        self._input_line.setEnabled(enabled)
        self._send_btn.setEnabled(enabled)
        if not enabled and not self._build_mode:
            self._input_line.setPlaceholderText("Processing… please wait")
        elif not self._build_mode:
            self._input_line.setPlaceholderText(
                "Ask a question, describe a task, or say 'build it'…")

    def set_build_mode(self, active: bool) -> None:
        """Enable/disable BUILD mode for input bar directive injection."""
        self._build_mode = active
        self._input_line.setEnabled(True)
        self._send_btn.setEnabled(True)
        if active:
            self._input_line.setPlaceholderText(
                "Inject directive — Manager picks it up at next cycle")
        else:
            self._input_line.setPlaceholderText(
                "Ask a question, describe a task, or say 'build it'…")

    def set_workspace(self, path: str) -> None:
        self._workspace = path

    def show_git_alert(self, message: str) -> None:
        """Show the git alert banner (non-blocking)."""
        self._git_alert_label.setText(f"Git: {message}")
        self._git_url_edit.clear()
        self._git_banner.setVisible(True)

    def hide_git_alert(self) -> None:
        """Hide the git alert banner."""
        self._git_banner.setVisible(False)

    def _on_git_connect(self) -> None:
        url = self._git_url_edit.text().strip()
        if not url or not self._workspace:
            self._git_alert_label.setText("Git: Please enter a valid URL.")
            return
        from core import git_manager as _gm
        ok, msg = _gm.setup_remote(self._workspace, url)
        if ok:
            self.hide_git_alert()
            _append_html(
                self._event_edit,
                f'<span style="color:{_GREEN}">Git connected: {_html.escape(msg)}</span>'
            )
        else:
            self._git_alert_label.setText(f"Git error: {msg}")

    # ── Public update methods (called by FirmDisplay) ─────────────────────────

    def set_header(self, task: str) -> None:
        display = task if len(task) <= 110 else task[:107] + "…"
        self._header.setText(f"AI Firm  ·  {display}")

    def update_manager(self, lines: list[str], mode: str) -> None:
        color = _MODE_COLORS.get(mode, _CYAN)
        if mode.startswith("PHASE"):
            color = _GREEN
        self._manager_box.setTitle(f"MANAGER — {mode}")
        self._manager_box.setStyleSheet(_group_style(color, color))
        self._manager_edit.setPlainText("\n".join(lines))
        sb = self._manager_edit.verticalScrollBar()
        if mode in ("REVIEWING", "DELIBERATING"):
            sb.setValue(sb.maximum())
        else:
            sb.setValue(0)

    def append_rejector(self, html_line: str) -> None:
        self._rejector_box.setVisible(True)
        _append_html(self._rejector_edit, html_line)

    def append_recruiter(self, html_line: str) -> None:
        _append_html(self._recruiter_edit, html_line)

    def append_event(self, html_line: str) -> None:
        _append_html(self._event_edit, html_line)

    def set_gate(self, decision: str, detail: str) -> None:
        color = _DECISION_COLORS.get(decision, _FG)
        self._gate_label.setVisible(True)
        self._gate_label.setText(f"GATE  —  {decision}   {detail}")
        self._gate_label.setStyleSheet(
            f"color: {color}; padding: 3px 10px;"
            f" border: 1px solid {color}; border-radius: 4px;"
        )

    def update_summarizer_title(self, status: str) -> None:
        title = f"SUMMARIZER — {status}" if status else "SUMMARIZER — events"
        self._event_box.setTitle(title)

    def add_worker(self, role: dict) -> None:
        card = WorkerCard(role)
        self._cards[role["role_id"]] = card
        # Insert before the trailing stretch so cards stay left-aligned
        pos = self._workers_layout.count() - 1
        self._workers_layout.insertWidget(pos, card)

    def append_worker(self, role_id: str, text: str) -> None:
        card = self._cards.get(role_id)
        if card:
            card.append_text(text)

    def set_worker_status(self, role_id: str, status: str) -> None:
        card = self._cards.get(role_id)
        if card:
            card.set_status(status)

    def remove_worker(self, role_id: str, status: str) -> None:
        card = self._cards.pop(role_id, None)
        if card:
            card.set_status(status)
            # Linger 1.8 s so the user can see the final status before it disappears
            QTimer.singleShot(1800, card.deleteLater)

    def clear_all_panels(self) -> None:
        """Wipe every live panel so the completion banner stands alone."""
        self._manager_edit.clear()
        self._manager_box.setTitle("MANAGER — PLANNING")
        self._manager_box.setStyleSheet(_group_style(_CYAN, _CYAN))
        self._rejector_edit.clear()
        self._rejector_box.setVisible(False)
        self._recruiter_edit.clear()
        self._event_edit.clear()
        self._gate_label.setVisible(False)
        for card in list(self._cards.values()):
            card.deleteLater()
        self._cards.clear()

    def show_task_complete(self, message: str, is_error: bool = False) -> None:
        """Clear all panels and display a loud completion / error banner."""
        self.clear_all_panels()
        color = _RED if is_error else _GREEN
        title = "TASK FAILED" if is_error else "TASK FINISHED"
        self._event_box.setTitle(f"SUMMARIZER — {title}")
        self._event_box.setStyleSheet(_group_style(color, color))
        _append_html(
            self._event_edit,
            f'<br><span style="color:{color}; font-size:22px; font-weight:bold;">'
            f'{_html.escape(message)}'
            f'</span><br>'
        )


# ── StartupDialog ─────────────────────────────────────────────────────────────

class StartupDialog(QDialog):
    """
    Collect task + workspace + per-model context lengths before the firm starts.

    Shown non-modally (via .show()) so the asyncio event loop can run a
    background model scan concurrently.  The caller awaits ``accepted_future``
    instead of calling .exec().
    """

    def __init__(
        self,
        initial_ctx: dict[str, int] | None = None,
        initial_web_fetch_enabled: bool | None = None,
        initial_mnemonic_os_enabled: bool | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("AI Firm — New Task")
        self.setMinimumWidth(640)
        # Non-modal: shown via .show(), not .exec()

        # Async handshake — awaited by _startup_and_run in main.py
        self._accepted_future: asyncio.Future = asyncio.get_event_loop().create_future()

        # Context-length / enable-disable state
        self._ctx_spinboxes: dict[str, QSpinBox] = {}
        self._ctx_checkboxes: dict[str, QPushButton] = {}
        self._ctx_labels: dict[str, QLabel] = {}
        self._ctx_grid: QGridLayout | None = None
        self._next_row: int = 0
        self._scan_status_lbl: QLabel | None = None
        self._rescan_callback = None  # set by main.py; called with no args
        self._resume_lookup_callback = None  # set by main.py; task/workspace -> resumable run
        self._resume_choice: str | None = None
        self._resume_candidate: dict | None = None
        self._web_fetch_button: QPushButton | None = None
        self._mnemonic_os_button: QPushButton | None = None
        self._toggle_toast: QLabel | None = None
        self._toggle_toast_fx: QGraphicsOpacityEffect | None = None
        self._toggle_toast_anim: QPropertyAnimation | None = None

        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(24, 24, 24, 24)

        # ── Heading ───────────────────────────────────────────────────────────
        heading = QLabel(
            f'<span style="font-size:20px; color:{_CYAN}; font-weight:bold;">'
            f'AI Firm</span>'
        )
        heading.setTextFormat(Qt.TextFormat.RichText)
        heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(heading)

        sub = QLabel("What would you like to build?")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setStyleSheet(f"color: {_COMMENT}; font-size: 13px;")
        layout.addWidget(sub)
        layout.addSpacing(8)

        # ── Task input ────────────────────────────────────────────────────────
        lbl_task = QLabel("Task description")
        lbl_task.setStyleSheet(f"color: {_FG}; font-weight: bold;")
        layout.addWidget(lbl_task)

        self._task_edit = QTextEdit()
        self._task_edit.setPlaceholderText(
            'e.g. "Build a Tkinter calculator with a history log"')
        self._task_edit.setFixedHeight(90)
        self._task_edit.setStyleSheet(
            f"QTextEdit {{ background: {_SURFACE}; border: 1px solid {_COMMENT};"
            f" border-radius: 4px; padding: 6px; color: {_FG}; }}"
        )
        layout.addWidget(self._task_edit)

        # ── Workspace picker ──────────────────────────────────────────────────
        ws_header = QHBoxLayout()
        lbl_ws = QLabel("Workspace directory  (files will be written here)")
        lbl_ws.setStyleSheet(f"color: {_FG}; font-weight: bold;")
        ws_header.addWidget(lbl_ws)
        ws_header.addStretch(1)

        self._toggle_toast = QLabel("")
        self._toggle_toast.setFixedWidth(220)
        self._toggle_toast.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._toggle_toast.setStyleSheet(
            f"color: {_CYAN}; font-size: 11px; font-weight: bold; padding-right: 8px;"
        )
        self._toggle_toast_fx = QGraphicsOpacityEffect(self._toggle_toast)
        self._toggle_toast.setGraphicsEffect(self._toggle_toast_fx)
        self._toggle_toast_fx.setOpacity(0.0)
        self._toggle_toast_anim = QPropertyAnimation(self._toggle_toast_fx, b"opacity", self)
        self._toggle_toast_anim.setDuration(900)
        self._toggle_toast_anim.setEasingCurve(QEasingCurve.Type.InOutQuad)
        self._toggle_toast_anim.finished.connect(self._on_toggle_toast_finished)
        ws_header.addWidget(self._toggle_toast, 0, Qt.AlignmentFlag.AlignRight)

        self._mnemonic_os_button = QPushButton("")
        self._mnemonic_os_button.setCheckable(True)
        self._mnemonic_os_button.setChecked(
            get_mnemonic_os_enabled() if initial_mnemonic_os_enabled is None else initial_mnemonic_os_enabled
        )
        self._mnemonic_os_button.setFlat(True)
        self._mnemonic_os_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mnemonic_os_button.setFixedSize(34, 28)
        self._mnemonic_os_button.setIconSize(QSize(18, 18))
        self._mnemonic_os_button.setToolTip("Enable or disable MnemonicOS integration for this session")
        self._apply_mnemonic_os_button_style(self._mnemonic_os_button.isChecked())
        self._mnemonic_os_button.toggled.connect(self._on_mnemonic_os_toggled)
        ws_header.addWidget(self._mnemonic_os_button, 0, Qt.AlignmentFlag.AlignRight)

        self._web_fetch_button = QPushButton("")
        self._web_fetch_button.setCheckable(True)
        self._web_fetch_button.setChecked(
            get_web_fetch_enabled() if initial_web_fetch_enabled is None else initial_web_fetch_enabled
        )
        self._web_fetch_button.setFlat(True)
        self._web_fetch_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._web_fetch_button.setFixedSize(32, 28)
        self._web_fetch_button.setIconSize(QSize(18, 18))
        self._web_fetch_button.setToolTip("Enable or disable online fetch for this session")
        self._apply_web_fetch_button_style(self._web_fetch_button.isChecked())
        self._web_fetch_button.toggled.connect(self._on_web_fetch_toggled)
        ws_header.addWidget(self._web_fetch_button, 0, Qt.AlignmentFlag.AlignRight)
        layout.addLayout(ws_header)

        ws_row = QHBoxLayout()
        self._ws_edit = QLineEdit()
        self._ws_edit.setPlaceholderText("/path/to/project")
        self._ws_edit.setText(str(Path.cwd()))
        ws_row.addWidget(self._ws_edit, 1)
        browse_btn = QPushButton("Browse…")
        browse_btn.clicked.connect(self._browse)
        ws_row.addWidget(browse_btn)
        layout.addLayout(ws_row)

        self._resume_box = QGroupBox("Interrupted Run Found")
        self._resume_box.setStyleSheet(_group_style(_YELLOW, _YELLOW))
        resume_layout = QVBoxLayout(self._resume_box)
        resume_layout.setContentsMargins(8, 8, 8, 8)
        resume_layout.setSpacing(6)

        self._resume_label = QLabel("")
        self._resume_label.setWordWrap(True)
        self._resume_label.setStyleSheet(f"color: {_YELLOW};")
        resume_layout.addWidget(self._resume_label)

        resume_btns = QHBoxLayout()
        self._resume_continue_btn = QPushButton("Resume")
        self._resume_continue_btn.clicked.connect(self._choose_resume)
        self._resume_fresh_btn = QPushButton("Start Fresh")
        self._resume_fresh_btn.clicked.connect(self._choose_fresh)
        resume_btns.addWidget(self._resume_continue_btn)
        resume_btns.addWidget(self._resume_fresh_btn)
        resume_btns.addStretch(1)
        resume_layout.addLayout(resume_btns)
        self._resume_box.setVisible(False)
        layout.addWidget(self._resume_box)

        # ── Context-length group ──────────────────────────────────────────────
        ctx_group = QGroupBox("Context lengths  (num_ctx per model)")
        ctx_group.setStyleSheet(_group_style(_COMMENT, _COMMENT))
        ctx_outer = QVBoxLayout(ctx_group)
        ctx_outer.setContentsMargins(8, 8, 8, 8)
        ctx_outer.setSpacing(4)

        # Status line + rescan button row
        status_row = QHBoxLayout()
        status_row.setSpacing(8)

        self._scan_status_lbl = QLabel("Checking for installed models…")
        self._scan_status_lbl.setStyleSheet(
            f"color: {_COMMENT}; font-size: 11px; font-style: italic;"
        )
        status_row.addWidget(self._scan_status_lbl, 1)

        self._rescan_btn = QPushButton("Rescan Models")
        self._rescan_btn.setFixedHeight(26)
        self._rescan_btn.setToolTip(
            "Re-scan installed Ollama models using the context lengths above"
        )
        self._rescan_btn.clicked.connect(self._on_rescan)
        status_row.addWidget(self._rescan_btn)

        ctx_outer.addLayout(status_row)

        # Scrollable grid for per-model rows (populated dynamically)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMaximumHeight(160)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        container = QWidget()
        self._ctx_grid = QGridLayout(container)
        self._ctx_grid.setContentsMargins(4, 4, 4, 4)
        self._ctx_grid.setHorizontalSpacing(8)
        self._ctx_grid.setVerticalSpacing(4)
        self._ctx_grid.setColumnStretch(0, 0)  # checkbox
        self._ctx_grid.setColumnStretch(1, 1)  # model name
        self._ctx_grid.setColumnStretch(2, 0)  # spinbox
        scroll.setWidget(container)
        ctx_outer.addWidget(scroll)
        layout.addWidget(ctx_group)

        # Populate immediately from initial_ctx (cache / known hardcoded values)
        if initial_ctx:
            for name, ctx_val in sorted(initial_ctx.items()):
                self.add_model_row(name, ctx_val)

        # ── Error label ───────────────────────────────────────────────────────
        self._err = QLabel()
        self._err.setStyleSheet(f"color: {_RED};")
        self._err.setWordWrap(True)
        self._err.setVisible(False)
        layout.addWidget(self._err)

        layout.addSpacing(8)

        # ── Start button ──────────────────────────────────────────────────────
        self._start_btn = QPushButton("Start Firm")
        self._start_btn.setStyleSheet(
            f"QPushButton {{ background: {_BLUE}; color: {_BG}; font-weight: bold;"
            f" font-size: 14px; padding: 9px 28px; border-radius: 6px; border: none; }}"
            f"QPushButton:hover   {{ background: {_CYAN}; }}"
            f"QPushButton:pressed {{ background: {_GREEN}; }}"
        )
        self._start_btn.clicked.connect(self._validate_and_accept)
        layout.addWidget(self._start_btn, 0, Qt.AlignmentFlag.AlignCenter)

        self._task_edit.textChanged.connect(self._clear_resume_prompt)
        self._ws_edit.textChanged.connect(self._clear_resume_prompt)

    # ── Dynamic scan updates ──────────────────────────────────────────────────

    def clear_model_rows(self) -> None:
        """Remove all model rows from the grid (called before a rescan)."""
        if self._ctx_grid is None:
            return
        while self._ctx_grid.count():
            item = self._ctx_grid.takeAt(0)
            if item and item.widget():
                item.widget().deleteLater()
        self._ctx_spinboxes.clear()
        self._ctx_checkboxes.clear()
        self._ctx_labels.clear()
        self._next_row = 0

    def add_model_row(self, name: str, ctx: int, description: str = "") -> None:
        """Add a model row to the context grid (idempotent — skips duplicates)."""
        if name in self._ctx_spinboxes or self._ctx_grid is None:
            return

        cb = QPushButton()
        cb.setCheckable(True)
        cb.setChecked(True)
        cb.setFixedSize(20, 20)
        cb.setToolTip("Uncheck to exclude this model from the session")
        cb.setStyleSheet(
            "QPushButton {"
            f"  background: {_SURFACE};"
            f"  border: 1px solid {_COMMENT};"
            "  border-radius: 4px;"
            "}"
            f"QPushButton:checked {{ background: {_CYAN}; border-color: {_CYAN}; }}"
        )

        lbl = QLabel(name)
        lbl.setStyleSheet(f"color: {_FG}; font-size: 11px;")
        lbl.setToolTip(description if description else name)

        sb = QSpinBox()
        sb.setRange(512, 131072)
        sb.setSingleStep(1024)
        sb.setValue(ctx)
        sb.setFixedWidth(100)
        sb.setAlignment(Qt.AlignmentFlag.AlignRight)
        sb.setToolTip("KV-cache context window size (tokens)")

        def _on_toggle(checked: bool) -> None:
            lbl.setEnabled(checked)
            sb.setEnabled(checked)

        cb.toggled.connect(_on_toggle)

        self._ctx_grid.addWidget(cb,  self._next_row, 0, Qt.AlignmentFlag.AlignVCenter)
        self._ctx_grid.addWidget(lbl, self._next_row, 1, Qt.AlignmentFlag.AlignVCenter)
        self._ctx_grid.addWidget(sb,  self._next_row, 2, Qt.AlignmentFlag.AlignVCenter)

        self._ctx_checkboxes[name] = cb
        self._ctx_labels[name] = lbl
        self._ctx_spinboxes[name] = sb
        self._next_row += 1

    def update_model_description(self, name: str, description: str) -> None:
        """Set or update the description tooltip for an existing model row."""
        lbl = self._ctx_labels.get(name)
        if lbl and description:
            lbl.setToolTip(description)

    @property
    def disabled_models(self) -> set[str]:
        """Names of models the user has unchecked (excluded from this session)."""
        return {name for name, cb in self._ctx_checkboxes.items() if not cb.isChecked()}

    def _on_rescan(self) -> None:
        if self._rescan_callback is not None:
            self._rescan_callback()

    def set_rescan_enabled(self, enabled: bool) -> None:
        self._rescan_btn.setEnabled(enabled)
        self._start_btn.setEnabled(enabled)

    def set_scan_status(self, msg: str) -> None:
        """Update the status label (strips Rich markup, safe to call from async)."""
        if self._scan_status_lbl is not None:
            plain = re.sub(r"\[[^\]]*\]", "", msg)
            self._scan_status_lbl.setText(plain)

    # ── Internal ──────────────────────────────────────────────────────────────

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(
            self, "Select workspace", self._ws_edit.text())
        if d:
            self._ws_edit.setText(d)

    def _clear_resume_prompt(self) -> None:
        self._resume_choice = None
        self._resume_candidate = None
        self._resume_box.setVisible(False)

    def _show_resume_prompt(self, candidate: dict) -> None:
        self._resume_candidate = candidate
        self._resume_choice = None
        reason = candidate.get("interruption_reason", "(no reason recorded)")
        self._resume_label.setText(
            f"Task: {candidate.get('task_text', '(unknown)')}\n"
            f"Run ID: {candidate.get('run_id', '')}\n"
            f"Last updated: {candidate.get('last_updated_at', '')}\n"
            f"Tier: {candidate.get('tier', '')}  ·  Phase: {candidate.get('current_phase', 1)}\n"
            f"Resume entrypoint: {candidate.get('resume_entrypoint', 'manager_plan')}\n"
            f"Reason: {reason}"
        )
        self._resume_box.setVisible(True)

    def _choose_resume(self) -> None:
        self._resume_choice = "resume"
        self._err.setVisible(False)
        if not self._accepted_future.done():
            self._accepted_future.set_result(True)
        self.hide()

    def _choose_fresh(self) -> None:
        self._resume_choice = "fresh"
        self._err.setVisible(False)
        if not self._accepted_future.done():
            self._accepted_future.set_result(True)
        self.hide()

    def _validate_and_accept(self) -> None:
        from core.workspace import check_safety

        task = self._task_edit.toPlainText().strip()
        if not task:
            self._show_err("Please enter a task description.")
            return

        ws = Path(self._ws_edit.text().strip())
        if not ws.exists():
            self._show_err(f"Directory does not exist: {ws}")
            return

        safe, reason = check_safety(ws)
        if not safe:
            self._show_err(f"Unsafe workspace: {reason}")
            return

        if self._resume_lookup_callback is not None and self._resume_choice is None:
            try:
                candidate = self._resume_lookup_callback(task, ws)
            except Exception:
                candidate = None
            if candidate:
                self._show_resume_prompt(candidate)
                return

        self._err.setVisible(False)
        if not self._accepted_future.done():
            self._accepted_future.set_result(True)
        self.hide()

    def _show_err(self, msg: str) -> None:
        self._err.setText(msg)
        self._err.setVisible(True)

    def _on_web_fetch_toggled(self, checked: bool) -> None:
        self._apply_web_fetch_button_style(checked)
        self._show_toggle_toast(
            "online function enabled" if checked else "online function disabled",
            _GREEN if checked else _COMMENT,
        )

    def _on_mnemonic_os_toggled(self, checked: bool) -> None:
        self._apply_mnemonic_os_button_style(checked)
        self._show_toggle_toast(
            "MnemonicOS enabled" if checked else "MnemonicOS disabled",
            _GREEN if checked else _COMMENT,
        )

    def _show_toggle_toast(self, message: str, color: str) -> None:
        if self._toggle_toast is None or self._toggle_toast_fx is None or self._toggle_toast_anim is None:
            return
        self._toggle_toast_anim.stop()
        self._toggle_toast.setText(message)
        self._toggle_toast.setStyleSheet(
            f"color: {color}; font-size: 11px; font-weight: bold; padding-right: 8px;"
        )
        self._toggle_toast_fx.setOpacity(1.0)
        self._toggle_toast_anim.setStartValue(1.0)
        self._toggle_toast_anim.setEndValue(0.0)
        self._toggle_toast_anim.start()

    def _on_toggle_toast_finished(self) -> None:
        if self._toggle_toast is None or self._toggle_toast_fx is None:
            return
        self._toggle_toast.setText("")
        self._toggle_toast_fx.setOpacity(0.0)

    def _apply_web_fetch_button_style(self, checked: bool) -> None:
        if self._web_fetch_button is None:
            return
        accent = _CYAN if checked else _COMMENT
        self._web_fetch_button.setIcon(_make_globe_icon(accent))
        self._web_fetch_button.setIconSize(QSize(18, 18))
        self._web_fetch_button.setStyleSheet(
            "QPushButton {"
            "  background: transparent;"
            "  border: none;"
            "  padding: 0;"
            "}"
            "QPushButton:hover { background: transparent; }"
            "QPushButton:pressed { background: transparent; }"
        )

    def _apply_mnemonic_os_button_style(self, checked: bool) -> None:
        if self._mnemonic_os_button is None:
            return
        accent = _MAGENTA if checked else _COMMENT
        self._mnemonic_os_button.setIcon(_make_bookshelf_icon(accent))
        self._mnemonic_os_button.setIconSize(QSize(18, 18))
        self._mnemonic_os_button.setStyleSheet(
            "QPushButton {"
            "  background: transparent;"
            "  border: none;"
            "  padding: 0;"
            "}"
            "QPushButton:hover { background: transparent; }"
            "QPushButton:pressed { background: transparent; }"
        )

    def closeEvent(self, event: QCloseEvent) -> None:
        """Closing the dialog (X button) signals rejection."""
        if not self._accepted_future.done():
            self._accepted_future.set_result(False)
        event.accept()

    # ── Properties ────────────────────────────────────────────────────────────

    @property
    def task(self) -> str:
        return self._task_edit.toPlainText().strip()

    @property
    def workspace(self) -> Path:
        return Path(self._ws_edit.text().strip())

    @property
    def context_lengths(self) -> dict[str, int]:
        """Return the user-edited context size for every model row."""
        return {name: sb.value() for name, sb in self._ctx_spinboxes.items()}

    @property
    def resume_choice(self) -> str | None:
        return self._resume_choice

    @property
    def resume_candidate(self) -> dict | None:
        return self._resume_candidate

    @property
    def web_fetch_enabled(self) -> bool:
        return bool(self._web_fetch_button and self._web_fetch_button.isChecked())

    @property
    def mnemonic_os_enabled(self) -> bool:
        return bool(self._mnemonic_os_button and self._mnemonic_os_button.isChecked())



# ── FirmDisplay — public API (mirrors core/display.py) ───────────────────────

class FirmDisplay:
    """
    Identical public interface to the terminal FirmDisplay in core/display.py.
    Drives a FirmWindow instead of Rich Live.

    Usage in main.py:
        window = FirmWindow()
        ui._window = window          # inject the window before start()
        loop.create_task(run_firm(task, cwd))
        with loop:
            loop.run_forever()       # qasync drives both Qt and asyncio
    """

    def __init__(self) -> None:
        self._window: FirmWindow | None = None
        self._manager_lines: list[str] = []
        self._manager_mode: str = "PLANNING"
        self._input_queue: asyncio.Queue = asyncio.Queue()

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def start(self, task: str) -> None:
        if self._window is None:
            raise RuntimeError("FirmDisplay.start() called before _window was set")
        self._window._send_callback = self._input_queue.put_nowait
        self._window.set_header(task)
        self._window.show()

    def stop(self) -> None:
        # Window stays open for post-run inspection; user closes it manually.
        pass

    async def get_user_input(self) -> str:
        """Await the next message typed into the input bar."""
        if self._window:
            self._window.set_input_enabled(True)
        return await self._input_queue.get()

    def set_input_enabled(self, enabled: bool) -> None:
        if self._window:
            self._window.set_input_enabled(enabled)

    def set_build_mode(self, active: bool) -> None:
        if self._window:
            self._window.set_build_mode(active)

    def show_task_complete(self, message: str, is_error: bool = False) -> None:
        if self._window:
            self._window.set_build_mode(False)
            self._window.show_task_complete(message, is_error=is_error)

    def show_git_alert(self, message: str, workspace: str = "") -> None:
        if self._window:
            if workspace:
                self._window.set_workspace(workspace)
            self._window.show_git_alert(message)

    def hide_git_alert(self) -> None:
        if self._window:
            self._window.hide_git_alert()

    def set_workspace(self, path: str) -> None:
        if self._window:
            self._window.set_workspace(path)

    def _refresh(self) -> None:
        pass  # Qt redraws widgets automatically — no manual refresh

    # ── Agent panels ──────────────────────────────────────────────────────────

    def add_agent(self, role: dict) -> None:
        disk_log.log_hire(role["role_id"], role["title"], role["model"])
        if self._window:
            self._window.add_worker(role)
            self._window.append_recruiter(
                f'<span style="color:{_COMMENT}">{_now()}</span>  '
                f'<b><span style="color:{_GREEN}">HIRED</span></b>  '
                f'{_html.escape(role["role_id"])}'
            )

    def append_agent(self, role_id: str, text: str) -> None:
        if self._window:
            self._window.append_worker(role_id, text)

    def set_agent_status(self, role_id: str, status: str) -> None:
        if self._window:
            self._window.set_worker_status(role_id, status)

    def close_agent(
        self,
        role_id: str,
        role: dict,
        output: str,
        sandbox_result: dict | None = None,
        status: Literal["DONE", "FAILED", "REVISION"] = "DONE",
    ) -> None:
        save_path = disk_log.save_agent(role, output, sandbox_result)
        if status == "DONE":
            disk_log.log_complete(role_id)
            color, label = _GREEN, "DONE"
        else:
            disk_log.log_fire(role_id, status)
            color, label = _RED, status
        if self._window:
            self._window.remove_worker(role_id, status)
            self._window.append_recruiter(
                f'<span style="color:{_COMMENT}">{_now()}</span>  '
                f'<b><span style="color:{color}">{label}</span></b>  '
                f'{_html.escape(role_id)}'
                f'  <span style="color:{_COMMENT}">→ {save_path.parent.name}</span>'
            )

    # ── Other panels ──────────────────────────────────────────────────────────

    def log_recruiter(self, message: str) -> None:
        if self._window:
            self._window.append_recruiter(
                f'<span style="color:{_COMMENT}">{_now()}</span>  '
                f'{_rich_to_html(message)}'
            )

    def set_manager(self, text: str, mode: str = "PLANNING") -> None:
        self._manager_mode = mode
        if text:
            self._manager_lines = text.splitlines()[-300:]
        if self._window:
            self._window.update_manager(self._manager_lines, mode)

    def log_rejector(self, phase: str, decision: str, feedback: str) -> None:
        colors = {
            "APPROVED": _GREEN, "MODIFY": _YELLOW,
            "REJECT": _RED,     "PASS": _COMMENT,
        }
        color = colors.get(decision, _FG)
        if self._window:
            self._window.append_rejector(
                f'<span style="color:{_COMMENT}">{_now()}</span>  '
                f'<b><span style="color:{color}">{_html.escape(decision)}</span></b>  '
                f'<span style="color:{_COMMENT}">[{_html.escape(phase)}]</span>  '
                f'{_html.escape(feedback)}'
            )

    def set_gate(self, decision: str, detail: str = "") -> None:
        if self._window:
            self._window.set_gate(decision, detail)

    def log_event(self, message: str) -> None:
        if self._window:
            self._window.append_event(
                f'<span style="color:{_COMMENT}">{_now()}</span>  '
                f'{_rich_to_html(message)}'
            )

    def set_summarizer(self, status: str) -> None:
        if self._window:
            self._window.update_summarizer_title(status)


# ── Singleton — mirrors core/display.py's `ui` ───────────────────────────────
ui = FirmDisplay()
