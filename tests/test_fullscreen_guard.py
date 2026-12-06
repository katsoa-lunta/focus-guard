"""Safe unit tests for fullscreen guarding; no real windows are modified."""
from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.fullscreen_guard import FullscreenGuard, WindowSnapshot


class FakeBackend:
    def __init__(self, hotkey_available: bool = True):
        self.hwnd = 101
        self.process_name = "player.exe"
        self.title = "Self-test player"
        self.monitor = (0, 0, 1920, 1080)
        self.original = WindowSnapshot(
            style=0x16CF0000,
            ex_style=0x00000100,
            rect=(100, 120, 740, 600),
            monitor_rect=self.monitor,
            placement={"showCmd": 1},
        )
        self.style = self.original.style
        self.ex_style = self.original.ex_style
        self.rect = self.original.rect
        self.alive = True
        self.hotkey_available = hotkey_available
        self.hotkey_registered = False
        self.emergency_pending = False
        self.apply_count = 0
        self.restore_count = 0
        self.activated = []
        self.control_syncs = []
        self.extra_windows = set()
        self.extra_topmost = {}
        self.keep_on_top_calls = []
        self.restore_topmost_calls = []

    def find_window(self, process_name, title_contains, excluded_hwnds):
        if self.hwnd in excluded_hwnds or process_name != self.process_name:
            return None
        if title_contains not in self.title.casefold():
            return None
        return self.hwnd

    def is_window(self, hwnd):
        return (self.alive and hwnd == self.hwnd) or hwnd in self.extra_windows

    def is_topmost(self, hwnd):
        if hwnd == self.hwnd:
            return bool(self.ex_style & 0x00000008)
        return self.extra_topmost.get(hwnd, False)

    def keep_on_top(self, hwnd):
        self.keep_on_top_calls.append(hwnd)
        self.extra_topmost[hwnd] = True
        return True

    def restore_topmost(self, hwnd, topmost):
        self.restore_topmost_calls.append((hwnd, topmost))
        self.extra_topmost[hwnd] = topmost

    def activate_window(self, hwnd):
        self.activated.append(hwnd)
        return True

    def keep_player_controls_above(self, hwnd):
        self.control_syncs.append(hwnd)

    def capture_window(self, hwnd):
        return WindowSnapshot(
            style=self.style,
            ex_style=self.ex_style,
            rect=self.rect,
            monitor_rect=self.monitor,
            placement=dict(self.original.placement),
        )

    def is_fullscreen(self, hwnd, snapshot):
        return (
            self.rect == snapshot.monitor_rect
            and not self.style & (0x00C00000 | 0x00040000)
            and bool(self.ex_style & 0x00000008)
        )

    def apply_fullscreen(self, hwnd, snapshot):
        self.apply_count += 1
        self.style &= ~(0x00C00000 | 0x00040000)
        self.ex_style |= 0x00000008
        self.rect = snapshot.monitor_rect
        return True

    def restore_window(self, hwnd, snapshot):
        self.restore_count += 1
        self.style = snapshot.style
        self.ex_style = snapshot.ex_style
        self.rect = snapshot.rect

    def register_emergency_hotkey(self):
        self.hotkey_registered = self.hotkey_available
        return self.hotkey_available

    def poll_emergency_hotkey(self):
        pending = self.emergency_pending
        self.emergency_pending = False
        return pending

    def unregister_emergency_hotkey(self):
        self.hotkey_registered = False


class FullscreenGuardTests(unittest.TestCase):
    def make_guard(self, backend, **kwargs):
        return FullscreenGuard(
            process_name="player.exe",
            title_contains="self-test",
            backend=backend,
            scan_interval=0.1,
            **kwargs,
        )

    def test_start_fails_safely_without_emergency_hotkey(self):
        backend = FakeBackend(hotkey_available=False)
        guard = self.make_guard(backend)
        try:
            self.assertFalse(guard.start())
            self.assertEqual(backend.apply_count, 0)
            self.assertIsNone(guard.target_hwnd)
        finally:
            guard.stop()

    def test_exit_fullscreen_is_reapplied_and_stop_restores(self):
        backend = FakeBackend()
        guard = self.make_guard(backend)
        guard.scan_once()
        self.assertTrue(backend.is_fullscreen(backend.hwnd, backend.original))

        # Simulate the player trying to leave fullscreen.
        backend.style = backend.original.style
        backend.ex_style = backend.original.ex_style
        backend.rect = (200, 220, 640, 480)
        guard.scan_once()
        self.assertEqual(backend.apply_count, 2)
        self.assertTrue(backend.is_fullscreen(backend.hwnd, backend.original))

        guard.stop()
        guard.stop()  # stop is idempotent and must not restore twice
        self.assertEqual(backend.restore_count, 1)
        self.assertEqual(backend.style, backend.original.style)
        self.assertEqual(backend.ex_style, backend.original.ex_style)
        self.assertEqual(backend.rect, backend.original.rect)

    def test_player_gets_focus_once_and_controls_stay_above(self):
        backend = FakeBackend()
        guard = self.make_guard(backend)
        guard.scan_once()
        self.assertEqual(backend.activated, [backend.hwnd])
        self.assertEqual(backend.control_syncs, [backend.hwnd])

        # Stable scans keep controls accessible without repeatedly stealing focus.
        guard.scan_once()
        self.assertEqual(backend.activated, [backend.hwnd])
        self.assertEqual(backend.control_syncs, [backend.hwnd, backend.hwnd])
        guard.stop()

    def test_focusguard_is_visible_exception_and_topmost_state_is_restored(self):
        backend = FakeBackend()
        focusguard_hwnd = 202
        backend.extra_windows.add(focusguard_hwnd)
        backend.extra_topmost[focusguard_hwnd] = False
        guard = self.make_guard(backend, excluded_hwnds={focusguard_hwnd})
        guard.scan_once()
        self.assertEqual(backend.keep_on_top_calls, [focusguard_hwnd])
        self.assertTrue(backend.extra_topmost[focusguard_hwnd])

        guard.stop()
        guard.stop()
        self.assertEqual(
            backend.restore_topmost_calls, [(focusguard_hwnd, False)]
        )
        self.assertFalse(backend.extra_topmost[focusguard_hwnd])

    def test_emergency_restores_before_callback(self):
        backend = FakeBackend()
        callback_called = threading.Event()
        observations = []

        def on_emergency():
            observations.append(
                (
                    backend.restore_count,
                    backend.rect,
                    backend.style,
                    backend.ex_style,
                )
            )
            callback_called.set()

        guard = self.make_guard(backend, on_emergency=on_emergency)
        try:
            self.assertTrue(guard.start())
            deadline = time.monotonic() + 2
            while backend.apply_count == 0 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertGreater(backend.apply_count, 0)
            backend.emergency_pending = True
            self.assertTrue(callback_called.wait(2), "emergency callback was not invoked")
            self.assertEqual(observations[0][0], 1)
            self.assertEqual(observations[0][1:], (
                backend.original.rect,
                backend.original.style,
                backend.original.ex_style,
            ))
        finally:
            guard.stop()

    def test_preexisting_topmost_state_is_restored(self):
        backend = FakeBackend()
        backend.original.ex_style |= 0x00000008
        backend.ex_style = backend.original.ex_style
        guard = self.make_guard(backend)
        guard.scan_once()
        self.assertTrue(backend.ex_style & 0x00000008)
        guard.stop()
        self.assertEqual(backend.ex_style, backend.original.ex_style)
        self.assertTrue(backend.ex_style & 0x00000008)

    def test_excluded_window_is_never_touched(self):
        backend = FakeBackend()
        guard = self.make_guard(backend)
        guard.excluded_hwnds = {backend.hwnd}
        guard.scan_once()
        self.assertEqual(backend.apply_count, 0)
        self.assertEqual(backend.restore_count, 0)


if __name__ == "__main__":
    unittest.main()
