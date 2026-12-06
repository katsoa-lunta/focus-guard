"""Data tests for the dependency-free session statistics chart."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.config import AppConfig, FOCUS_MODE_FULLSCREEN, FOCUS_MODE_WHITELIST
from gui.stats_chart import session_chart_rows


class SessionChartDataTests(unittest.TestCase):
    def test_empty_sessions_have_empty_chart_rows(self):
        self.assertEqual(session_chart_rows([]), [])

    def test_rows_use_real_duration_and_completion_values(self):
        sessions = [
            {"started_at": "2026-11-12T09:30:00", "duration_minutes": 25, "completed": True},
            {"started_at": "2026-11-12T10:00:00", "duration_minutes": 10, "completed": False},
        ]
        rows = session_chart_rows(sessions)
        self.assertEqual([row["minutes"] for row in rows], [25, 10])
        self.assertEqual([row["completed"] for row in rows], [True, False])
        self.assertEqual([row["number"] for row in rows], [1, 2])
        self.assertEqual(rows[0]["date_label"], "11-12")

    def test_chart_is_bounded_to_latest_eight_and_handles_bad_values(self):
        sessions = [
            {"duration_minutes": index, "completed": False} for index in range(10)
        ]
        sessions.append({"duration_minutes": "not-a-number", "completed": True})
        rows = session_chart_rows(sessions)
        self.assertEqual(len(rows), 8)
        self.assertEqual(rows[0]["number"], 4)
        self.assertEqual(rows[-1]["minutes"], 0)


class FullscreenConfigTests(unittest.TestCase):
    def test_fullscreen_settings_round_trip(self):
        config = AppConfig(
            focus_mode=FOCUS_MODE_FULLSCREEN,
            fullscreen_player="vlc.exe",
            fullscreen_title="Biology class",
        )
        loaded = AppConfig.from_dict(config.to_dict())
        self.assertEqual(loaded.focus_mode, FOCUS_MODE_FULLSCREEN)
        self.assertEqual(loaded.fullscreen_player, "vlc.exe")
        self.assertEqual(loaded.fullscreen_title, "Biology class")

    def test_unknown_mode_falls_back_to_whitelist(self):
        loaded = AppConfig.from_dict({"focus_mode": "unknown"})
        self.assertEqual(loaded.focus_mode, FOCUS_MODE_WHITELIST)


if __name__ == "__main__":
    unittest.main()
