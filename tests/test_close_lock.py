"""Regression test for the application-level X / Alt+F4 close lock."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gui.app import FocusGuardApp


class CloseLockTests(unittest.TestCase):
    def test_close_request_does_not_stop_timer_or_destroy_window(self):
        app = SimpleNamespace(
            root=Mock(),
            timer=Mock(),
            _stop_guards=Mock(),
            _closing=False,
        )

        FocusGuardApp._on_close(app)

        app.root.destroy.assert_not_called()
        app.timer.stop.assert_not_called()
        app._stop_guards.assert_not_called()
        self.assertFalse(app._closing)


if __name__ == "__main__":
    unittest.main()
