import tempfile
import unittest
from datetime import datetime as real_datetime
from pathlib import Path
from unittest import mock

from core import firm_memory as fm
from core import mnemonic_bridge as bridge


class _FixedDateTime:
    @classmethod
    def now(cls):
        return real_datetime(2026, 4, 16, 10, 11, 12)


class MnemonicosCleanupTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.firm_home = Path(self.temp_dir.name)

        self.original_firm_home = fm._FIRM_HOME
        self.original_mnemo_available = fm._MNEMO_AVAILABLE
        self.original_mnemo = getattr(fm, "_mnemo", None)

        fm._FIRM_HOME = self.firm_home
        fm._MNEMO_AVAILABLE = True
        fm._mnemo = mock.Mock()
        fm._mnemo.is_mnemonic_os_available.return_value = True
        fm._mnemo.format_experience_as_session.return_value = "experience-session"
        fm._mnemo.format_firm_memory_as_session.return_value = "firm-session"
        fm._mnemo.format_pattern_as_session.return_value = "pattern-session"

        self._write_defaults()
        self.addCleanup(self._restore_module_state)

    def _restore_module_state(self):
        fm._FIRM_HOME = self.original_firm_home
        fm._MNEMO_AVAILABLE = self.original_mnemo_available
        if self.original_mnemo is not None:
            fm._mnemo = self.original_mnemo

    def _write_defaults(self):
        (self.firm_home / "firm_memory.md").write_text("# Firm Memory\n\n")
        (self.firm_home / "tool_memory.md").write_text("# Tool Memory\n\n")
        (self.firm_home / "pattern_library.md").write_text("# Pattern Library\n\n## PATTERNS: Planning\n\n")
        (self.firm_home / "success_board.md").write_text(
            "# Success Board\n\n| Date | Task | Phase | What Worked | Tags |\n|------|------|-------|-------------|------|\n"
        )
        (self.firm_home / "failure_board.md").write_text(
            "# Failure Board\n\n| Date | Task | Phase | What Failed | Recovery | Tags |\n|------|------|-------|-------------|----------|------|\n"
        )

    def test_mnemo_session_slug_appends_timestamp(self):
        with mock.patch.object(fm, "datetime", _FixedDateTime):
            slug = fm._mnemo_session_slug("tool-exp", "Run Python", max_length=40)

        self.assertEqual(slug, "tool-exp-run-python-20260416-1011")

    def test_append_tool_experience_uses_timestamped_slug(self):
        with mock.patch.object(fm, "datetime", _FixedDateTime):
            fm.append_tool_experience(
                tool="Run Python",
                task_context="Testing code execution",
                phase=1,
                why_used="Verify code",
                what_happened="exit 0",
                nuance="Useful after write_file",
                next_time_guidance="Run it first",
                what_not_to_do="Skip execution",
                tags=["python"],
            )

        self.assertTrue((self.firm_home / "tool_memory.md").read_text().count("Tool: Run Python") == 1)
        fm._mnemo.ingest_mnemonic_session.assert_called_once()
        ingest_args = fm._mnemo.ingest_mnemonic_session.call_args.args
        self.assertEqual(ingest_args[1], "tool-exp-run-python-20260416-1011")

    def test_append_firm_memory_uses_timestamped_slug(self):
        with mock.patch.object(fm, "datetime", _FixedDateTime):
            fm.append_firm_memory(
                task_title="Build Mnemonic Cleanup",
                outcome="SUCCESS",
                phase_count=2,
                rejector_loop_count=0,
                learnings=["Keep local memory authoritative"],
                tags=["build"],
            )

        self.assertIn("Build Mnemonic Cleanup", (self.firm_home / "firm_memory.md").read_text())
        fm._mnemo.ingest_mnemonic_session.assert_called_once()
        ingest_args = fm._mnemo.ingest_mnemonic_session.call_args.args
        self.assertEqual(ingest_args[1], "firm-mem-build-mnemonic-cleanup-20260416-1011")

    def test_append_pattern_uses_timestamped_slug(self):
        with mock.patch.object(fm, "datetime", _FixedDateTime):
            fm.append_pattern("Planning", "Prefer local memory before broader context")

        self.assertIn("- Prefer local memory before broader context", (self.firm_home / "pattern_library.md").read_text())
        fm._mnemo.ingest_mnemonic_session.assert_called_once()
        ingest_args = fm._mnemo.ingest_mnemonic_session.call_args.args
        self.assertEqual(ingest_args[1], "pattern-planning-20260416-1011")

    def test_append_board_row_keeps_local_write_without_mnemo_sync(self):
        with mock.patch.object(fm, "datetime", _FixedDateTime):
            fm.append_board_row(
                "success",
                "Integrate MnemonicOS",
                "2",
                "Kept local memory first",
                "",
                "#memory",
            )

        board_text = (self.firm_home / "success_board.md").read_text()
        self.assertIn("Integrate MnemonicOS", board_text)
        fm._mnemo.ingest_mnemonic_session.assert_not_called()

    def test_append_firm_memory_degrades_gracefully_when_mnemo_unavailable(self):
        fm._mnemo.is_mnemonic_os_available.return_value = False

        with mock.patch.object(fm, "datetime", _FixedDateTime):
            fm.append_firm_memory(
                task_title="Graceful fallback",
                outcome="SUCCESS",
                phase_count=1,
                rejector_loop_count=0,
                learnings=["Still writes locally"],
                tags=["test"],
            )

        self.assertIn("Graceful fallback", (self.firm_home / "firm_memory.md").read_text())
        fm._mnemo.ingest_mnemonic_session.assert_not_called()

    def test_design_note_replaces_stale_language(self):
        doc = Path("development/mnemonicos_integration.md").read_text()

        self.assertIn("MnemonicOS Integration Design Note", doc)
        self.assertIn("Local `.aifirm/` task memory and `database/` firm memory remain the system of record.", doc)
        self.assertIn("No backfill is performed for existing local memory.", doc)
        self.assertNotIn("scaffolded", doc.lower())
        self.assertNotIn("unwired", doc.lower())

    def test_raw_tool_event_formatter_is_removed(self):
        self.assertFalse(hasattr(bridge, "format_tool_event_as_session"))


if __name__ == "__main__":
    unittest.main()
