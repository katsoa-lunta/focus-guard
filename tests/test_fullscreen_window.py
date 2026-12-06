"""Windows integration test with a native player and a Tk FocusGuard window.

Only windows owned by this test process are changed or destroyed.  No other
application is selected or terminated, and the test never touches the proxy.
"""
from __future__ import annotations

import ctypes
import sys
import time
import tkinter as tk
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.fullscreen_guard import FullscreenGuard, _MSG, _Win32Backend


def pump_messages(backend, focus) -> None:
    """Process both Tk events and this thread's native Win32 player messages."""
    focus.update()
    u = backend.user32
    u.TranslateMessage.argtypes = [ctypes.POINTER(_MSG)]
    u.TranslateMessage.restype = wintypes.BOOL
    u.DispatchMessageW.argtypes = [ctypes.POINTER(_MSG)]
    u.DispatchMessageW.restype = ctypes.c_ssize_t
    message = _MSG()
    while u.PeekMessageW(ctypes.byref(message), None, 0, 0, backend.PM_REMOVE):
        u.TranslateMessage(ctypes.byref(message))
        u.DispatchMessageW(ctypes.byref(message))


def wait_for(backend, predicate, focus, timeout=4.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pump_messages(backend, focus)
        if predicate():
            return True
        time.sleep(0.02)
    pump_messages(backend, focus)
    return bool(predicate())


def click_focusguard(backend, focus, focus_hwnd) -> bool:
    """Simulate the real Start-click that grants foreground rights to this process."""
    from core.fullscreen_guard import _POINT, _RECT

    u = backend.user32
    u.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
    u.GetCursorPos.restype = wintypes.BOOL
    u.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    u.SetCursorPos.restype = wintypes.BOOL
    u.mouse_event.argtypes = [
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_size_t,
    ]
    u.mouse_event.restype = None
    previous_cursor = _POINT()
    u.GetCursorPos(ctypes.byref(previous_cursor))
    focus.attributes("-topmost", True)
    focus.update()
    rect = _RECT()
    root = backend.root_window(focus_hwnd)
    u.GetWindowRect(root, ctypes.byref(rect))
    u.SetCursorPos(rect.left + 40, rect.top + 40)
    u.mouse_event(0x0002, 0, 0, 0, 0)  # LEFTDOWN
    u.mouse_event(0x0004, 0, 0, 0, 0)  # LEFTUP
    try:
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            pump_messages(backend, focus)
            if int(u.GetForegroundWindow() or 0) == root:
                return True
            time.sleep(0.02)
        return False
    finally:
        u.SetCursorPos(previous_cursor.x, previous_cursor.y)
        focus.attributes("-topmost", False)
        focus.update()


def create_native_player(backend, title: str) -> int:
    """Create a standard custom-class top-level window, not a dialog control."""
    u = backend.user32
    k = backend.kernel32
    wnd_proc_type = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t,
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    )

    class WNDCLASS(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT),
            ("lpfnWndProc", wnd_proc_type),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HCURSOR),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    u.DefWindowProcW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    u.DefWindowProcW.restype = ctypes.c_ssize_t

    @wnd_proc_type
    def wnd_proc(hwnd, message, wparam, lparam):
        return u.DefWindowProcW(hwnd, message, wparam, lparam)

    # Retain the callback for as long as the registered native class can use it.
    backend._test_wnd_proc = wnd_proc
    k.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    k.GetModuleHandleW.restype = wintypes.HMODULE
    instance = k.GetModuleHandleW(None)
    class_name = f"FocusGuardTestPlayer_{time.time_ns()}"
    window_class = WNDCLASS()
    window_class.lpfnWndProc = wnd_proc
    window_class.hInstance = instance
    window_class.hbrBackground = 5  # COLOR_WINDOW + 1
    window_class.lpszClassName = class_name
    u.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASS)]
    u.RegisterClassW.restype = wintypes.ATOM
    if not u.RegisterClassW(ctypes.byref(window_class)):
        raise ctypes.WinError(ctypes.get_last_error())

    u.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    u.CreateWindowExW.restype = wintypes.HWND
    u.DestroyWindow.argtypes = [wintypes.HWND]
    u.DestroyWindow.restype = wintypes.BOOL
    hwnd = u.CreateWindowExW(
        0,
        class_name,
        title,
        0x10CF0000,  # WS_OVERLAPPEDWINDOW | WS_VISIBLE
        120,
        120,
        360,
        240,
        None,
        None,
        instance,
        None,
    )
    if not hwnd:
        raise ctypes.WinError(ctypes.get_last_error())
    return int(hwnd)


def main() -> int:
    if sys.platform != "win32":
        print("SKIP: temporary-window integration test requires Windows")
        return 0

    focus = tk.Tk()
    focus.title("FocusGuard Visibility SelfTest")
    focus.geometry("260x140+40+40")
    focus.attributes("-topmost", False)
    focus.update()
    # Model the real user clicking Start inside FocusGuard.
    focus.lift()
    focus.focus_force()
    focus.update()

    backend = _Win32Backend()
    backend.user32.GetForegroundWindow.argtypes = []
    backend.user32.GetForegroundWindow.restype = wintypes.HWND
    process_name = Path(sys.executable).name
    focus_hwnd = focus.winfo_id()
    focus_original_topmost = backend.is_topmost(focus_hwnd)
    if not click_focusguard(backend, focus, focus_hwnd):
        focus.destroy()
        raise RuntimeError("Could not establish the real-user foreground-input test precondition")
    unique_title = f"FocusGuard Native Player SelfTest {time.time_ns()}"
    hwnd = create_native_player(backend, unique_title)
    found = backend.find_window(process_name, unique_title.casefold(), {focus_hwnd})
    if found != hwnd:
        backend.user32.DestroyWindow(hwnd)
        focus.destroy()
        raise RuntimeError(f"Could not find the native test player: expected {hwnd}, got {found}")

    original = backend.capture_window(hwnd)
    guard = FullscreenGuard(
        process_name=process_name,
        title_contains=unique_title,
        excluded_hwnds={focus_hwnd},
        backend=backend,
        scan_interval=0.1,
    )
    try:
        if not guard.start():
            raise RuntimeError("Guard refused to start because its emergency hotkey was unavailable")
        if not wait_for(backend, lambda: backend.is_fullscreen(hwnd, original), focus):
            current = backend.capture_window(hwnd)
            raise AssertionError(
                "Native player did not enter guarded fullscreen: "
                f"status={guard._last_status!r}, target={guard.target_hwnd}, hwnd={hwnd}, "
                f"style={current.style:#x}, ex_style={current.ex_style:#x}, "
                f"rect={current.rect}, monitor={current.monitor_rect}"
            )
        if not wait_for(backend, lambda: backend.is_topmost(focus_hwnd), focus):
            raise AssertionError("FocusGuard exception window was not kept visible above the player")
        if not wait_for(
            backend,
            lambda: int(backend.user32.GetForegroundWindow() or 0) == hwnd,
            focus,
            timeout=2.0,
        ):
            foreground = int(backend.user32.GetForegroundWindow() or 0)
            retry_result = backend.activate_window(hwnd)
            raise AssertionError(
                "Player did not receive input focus after guarded fullscreen: "
                f"foreground={foreground}, player={hwnd}, "
                f"focusguard={backend.root_window(focus_hwnd)}, "
                f"retry_result={retry_result}, "
                f"after_retry={int(backend.user32.GetForegroundWindow() or 0)}"
            )

        backend.restore_window(hwnd, original)  # simulate an exit attempt
        if not wait_for(backend, lambda: backend.is_fullscreen(hwnd, original), focus):
            raise AssertionError("Guard did not restore fullscreen after an exit attempt")
        assert backend.is_topmost(focus_hwnd)

        guard.stop()
        while guard._thread is not None and guard._thread.is_alive():
            pump_messages(backend, focus)
            time.sleep(0.02)
        restored = backend.capture_window(hwnd)
        assert restored.style == original.style, (restored.style, original.style)
        assert restored.ex_style == original.ex_style, (restored.ex_style, original.ex_style)
        assert restored.topmost == original.topmost
        assert backend.is_topmost(focus_hwnd) == focus_original_topmost
        assert all(
            abs(actual - expected) <= 4
            for actual, expected in zip(restored.rect, original.rect)
        ), (restored.rect, original.rect)
        print(
            "Native-window test passed: fullscreen enforced, player focused, "
            "FocusGuard kept visible during Tk events, exit repaired and states restored"
        )
    finally:
        guard.stop()
        while guard._thread is not None and guard._thread.is_alive():
            pump_messages(backend, focus)
            time.sleep(0.02)
        if backend.is_window(hwnd):
            backend.user32.DestroyWindow(hwnd)
        focus.update()
        focus.destroy()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
