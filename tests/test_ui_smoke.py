"""Build the real CustomTkinter UI briefly, then close it automatically.

No focus session is started, so no process is terminated and no proxy is changed.
The configuration path is intentionally non-existent and is never saved.
"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.config import ConfigManager
from core.timer import TimerState
from gui.app import FocusGuardApp


class FakeFullscreenGuard:
    instances = []

    def __init__(self, *args, **kwargs):
        self.start_count = 0
        self.stop_count = 0
        self.__class__.instances.append(self)

    def start(self):
        self.start_count += 1
        return True

    def stop(self):
        self.stop_count += 1


def main() -> int:
    config_path = ROOT / "tests" / "ui_smoke_config_do_not_create.json"
    manager = ConfigManager(path=str(config_path))
    app = FocusGuardApp(config_manager=manager)

    def exercise_and_close():
        try:
            # The window-manager X / Alt+F4 path must not terminate the program.
            app._on_close()
            app.root.update()
            assert app.root.winfo_exists()
            assert not app._closing

            # Empty-data state, then real in-memory sessions and refresh.
            assert app.stats_chart._rows == []
            manager.config.sessions = [
                {
                    "started_at": "2026-11-12T09:30:00",
                    "duration_minutes": 25,
                    "completed": True,
                    "blocked_apps": 0,
                    "blocked_websites": 0,
                },
                {
                    "started_at": "2026-11-12T10:00:00",
                    "duration_minutes": 10,
                    "completed": False,
                    "blocked_apps": 0,
                    "blocked_websites": 0,
                },
            ]
            app._refresh_stats()
            assert len(app.stats_chart._rows) == 2
            app.mode_var.set(app._mode_labels["online_class_fullscreen"])
            app._on_mode_change()
            app.root.update()
            assert app.player_panel.winfo_ismapped()

            # UI integration uses a fake guard: no real window or process is touched.
            manager.save = lambda: None
            FakeFullscreenGuard.instances.clear()
            with (
                patch("gui.app.FullscreenGuard", FakeFullscreenGuard),
                patch("gui.app.ProcessGuard") as process_guard_class,
                patch("gui.app.WebGuard") as web_guard_class,
            ):
                app._start()
                guard = FakeFullscreenGuard.instances[0]
                assert guard.start_count == 1
                assert app.process_guard is None and app.web_guard is None
                process_guard_class.assert_not_called()
                web_guard_class.assert_not_called()

                app._pause()  # must restore through guard.stop()
                assert guard.stop_count == 1
                assert app.timer.get_tick().state == TimerState.PAUSED
                app._resume()
                assert guard.start_count == 2

                # Emergency exit intentionally bypasses strict mode.
                manager.config.strict_mode = True
                app._emergency_exit()
                assert guard.stop_count == 2
                assert app.fullscreen_guard is None
                assert app.timer.get_tick().state == TimerState.IDLE
        finally:
            # Test-only teardown bypasses the intentional X/Alt+F4 close lock.
            app.root.destroy()

    app.root.after(150, exercise_and_close)
    app.run()
    assert not config_path.exists(), "UI smoke test must not write user configuration"
    print(
        "UI smoke test passed: close lock, chart refresh, fullscreen-only guard "
        "wiring, pause/resume restoration and strict-mode emergency exit"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
