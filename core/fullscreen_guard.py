"""Keep one user-selected media-player window in borderless fullscreen.

This module never terminates processes and never changes proxy settings.  The
Win32 backend is deliberately small and uses only the Python standard library.
A backend interface keeps the guard logic testable without touching real apps.
"""
from __future__ import annotations

import ctypes
import logging
import os
import threading
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

EMERGENCY_HOTKEY = "Ctrl + Alt + Shift + F12"


@dataclass
class WindowSnapshot:
    """Original state needed to put a window back exactly as it was found."""

    style: int
    ex_style: int
    rect: tuple[int, int, int, int]
    monitor_rect: tuple[int, int, int, int]
    placement: Any = None

    @property
    def topmost(self) -> bool:
        return bool(self.ex_style & 0x00000008)  # WS_EX_TOPMOST


class FullscreenGuard:
    """Monitor and restore one selected player window.

    The global emergency shortcut is registered before any window is changed.
    If it cannot be registered, ``start`` fails safely and the focus session can
    choose not to start.  ``stop`` is idempotent and restores every window that
    this instance manipulated.
    """

    def __init__(
        self,
        process_name: str,
        title_contains: str = "",
        on_emergency: Optional[Callable[[], None]] = None,
        on_status: Optional[Callable[[str], None]] = None,
        excluded_hwnds: Optional[set[int]] = None,
        scan_interval: float = 0.35,
        backend: Any = None,
    ):
        self.process_name = Path(process_name.strip()).name.lower()
        self.title_contains = title_contains.strip().casefold()
        self.on_emergency = on_emergency
        self.on_status = on_status
        # Excluded windows are never selected as the player.  They are also the
        # deliberate visibility exceptions (currently FocusGuard's own window).
        self.excluded_hwnds = {int(hwnd) for hwnd in (excluded_hwnds or set())}
        self.scan_interval = max(0.1, float(scan_interval))
        self.backend = backend if backend is not None else self._default_backend()

        self._managed: dict[int, WindowSnapshot] = {}
        self._always_visible_topmost: dict[int, bool] = {}
        self._target_hwnd: Optional[int] = None
        self._running = False
        self._hotkey_ready = False
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._ready_event = threading.Event()
        self._lock = threading.RLock()
        self._last_status = ""

    @staticmethod
    def _default_backend() -> Any:
        if os.name != "nt":
            return None
        return _Win32Backend()

    @property
    def running(self) -> bool:
        return self._running

    @property
    def target_hwnd(self) -> Optional[int]:
        return self._target_hwnd

    def _emit_status(self, text: str) -> None:
        if text == self._last_status:
            return
        self._last_status = text
        if self.on_status:
            try:
                self.on_status(text)
            except Exception:
                logger.debug("Fullscreen status callback failed", exc_info=True)

    def start(self) -> bool:
        """Start monitoring; return False without changing windows on failure."""
        if self._running:
            return True
        if not self.process_name:
            self._emit_status("请先填写播放器进程名")
            return False
        if self.backend is None:
            self._emit_status("网课全屏专注模式目前仅支持 Windows")
            return False

        self._stop_event.clear()
        self._ready_event.clear()
        self._hotkey_ready = False
        self._running = True
        self._thread = threading.Thread(
            target=self._loop, name="fullscreen-guard", daemon=True
        )
        self._thread.start()
        self._ready_event.wait(timeout=3)
        if not self._hotkey_ready:
            self._running = False
            self.stop()
            self._emit_status(f"无法注册紧急热键 {EMERGENCY_HOTKEY}，已取消全屏守护")
            return False
        return True

    def stop(self) -> None:
        """Stop monitoring and restore original style, position and Z-order."""
        self._stop_event.set()
        thread = self._thread
        if (
            thread
            and thread.is_alive()
            and thread is not threading.current_thread()
        ):
            thread.join(timeout=3)
        self._restore_all()
        self._running = False

    def _keep_always_visible(self, player_hwnd: int) -> None:
        """Keep FocusGuard visible without activating it or stealing player input."""
        for hwnd in self.excluded_hwnds:
            if hwnd == player_hwnd or not self.backend.is_window(hwnd):
                continue
            if hwnd not in self._always_visible_topmost:
                self._always_visible_topmost[hwnd] = self.backend.is_topmost(hwnd)
            self.backend.keep_on_top(hwnd)

    def scan_once(self) -> None:
        """Find/re-fullscreen the selected window; safe to call directly in tests."""
        if not self.backend:
            return
        try:
            with self._lock:
                hwnd = self._target_hwnd
                if hwnd and not self.backend.is_window(hwnd):
                    self._managed.pop(hwnd, None)
                    self._target_hwnd = None
                    hwnd = None

                if hwnd is None:
                    hwnd = self.backend.find_window(
                        self.process_name,
                        self.title_contains,
                        self.excluded_hwnds,
                    )
                    if hwnd is None:
                        self._emit_status("未找到匹配的播放器窗口；请确认进程名和标题")
                        return
                    self._target_hwnd = hwnd
                    self._managed[hwnd] = self.backend.capture_window(hwnd)

                snapshot = self._managed[hwnd]
                fullscreen = self.backend.is_fullscreen(hwnd, snapshot)
                if not fullscreen:
                    if self.backend.apply_fullscreen(hwnd, snapshot):
                        # Clicking Start leaves focus on FocusGuard.  Return input
                        # focus once so Space, seeking and player shortcuts work.
                        self.backend.activate_window(hwnd)
                        fullscreen = True
                    else:
                        self._emit_status("无法设置播放器全屏；请检查播放器权限")

                if fullscreen:
                    # Some players implement the progress bar and pause button as
                    # owned top-level windows.  Preserve their geometry and style,
                    # but keep them above the video surface instead of underneath.
                    self.backend.keep_player_controls_above(hwnd)
                    self._keep_always_visible(hwnd)
                    self._emit_status("播放器已保持全屏置顶；其他程序不会被关闭")
        except Exception as exc:
            logger.debug("Fullscreen scan failed: %s", exc, exc_info=True)
            self._emit_status("全屏守护暂时无法访问播放器窗口")

    def _restore_all(self) -> None:
        with self._lock:
            items = list(self._managed.items())
            always_visible = list(self._always_visible_topmost.items())
            self._managed.clear()
            self._always_visible_topmost.clear()
            self._target_hwnd = None
        if not self.backend:
            return
        for hwnd, snapshot in items:
            try:
                self.backend.restore_window(hwnd, snapshot)
            except Exception:
                logger.warning("Failed to restore window %s", hwnd, exc_info=True)
        for hwnd, topmost in always_visible:
            try:
                self.backend.restore_topmost(hwnd, topmost)
            except Exception:
                logger.warning("Failed to restore visibility window %s", hwnd, exc_info=True)

    def _loop(self) -> None:
        hotkey_registered = False
        try:
            hotkey_registered = bool(self.backend.register_emergency_hotkey())
            if not hotkey_registered:
                return
            self._hotkey_ready = True
            self._ready_event.set()
            self._emit_status(f"全屏守护已启动；紧急退出：{EMERGENCY_HOTKEY}")

            while not self._stop_event.is_set():
                if self.backend.poll_emergency_hotkey():
                    # Restore first, then notify the UI.  The emergency path must
                    # work even when strict mode disables the normal Stop button.
                    self._restore_all()
                    self._emit_status("已紧急退出全屏守护，播放器窗口已恢复")
                    if self.on_emergency:
                        try:
                            self.on_emergency()
                        except Exception:
                            logger.debug("Emergency callback failed", exc_info=True)
                    return
                self.scan_once()
                self._stop_event.wait(self.scan_interval)
        except Exception as exc:
            logger.error("Fullscreen guard stopped unexpectedly: %s", exc, exc_info=True)
            self._emit_status("全屏守护异常停止，正在恢复播放器窗口")
        finally:
            self._ready_event.set()
            self._stop_event.set()
            self._restore_all()
            if hotkey_registered:
                try:
                    self.backend.unregister_emergency_hotkey()
                except Exception:
                    logger.debug("Failed to unregister emergency hotkey", exc_info=True)
            self._hotkey_ready = False
            self._running = False


# ---- Win32 backend -------------------------------------------------------


if os.name == "nt":

    class _POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


    class _RECT(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG),
            ("top", wintypes.LONG),
            ("right", wintypes.LONG),
            ("bottom", wintypes.LONG),
        ]


    class _WINDOWPLACEMENT(ctypes.Structure):
        _fields_ = [
            ("length", wintypes.UINT),
            ("flags", wintypes.UINT),
            ("showCmd", wintypes.UINT),
            ("ptMinPosition", _POINT),
            ("ptMaxPosition", _POINT),
            ("rcNormalPosition", _RECT),
        ]


    class _MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", _RECT),
            ("rcWork", _RECT),
            ("dwFlags", wintypes.DWORD),
        ]


    class _MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("message", wintypes.UINT),
            ("wParam", wintypes.WPARAM),
            ("lParam", wintypes.LPARAM),
            ("time", wintypes.DWORD),
            ("pt", _POINT),
        ]


class _Win32Backend:
    """Small, explicit-signature Win32 wrapper used only on Windows."""

    GWL_STYLE = -16
    GWL_EXSTYLE = -20
    GW_OWNER = 4
    WS_CAPTION = 0x00C00000
    WS_THICKFRAME = 0x00040000
    WS_CHILD = 0x40000000
    WS_EX_TOPMOST = 0x00000008
    WS_EX_TOOLWINDOW = 0x00000080
    SW_RESTORE = 9
    SWP_NOSIZE = 0x0001
    SWP_NOMOVE = 0x0002
    SWP_NOACTIVATE = 0x0010
    SWP_FRAMECHANGED = 0x0020
    SWP_SHOWWINDOW = 0x0040
    HWND_TOPMOST = -1
    HWND_NOTOPMOST = -2
    MONITOR_DEFAULTTONEAREST = 2
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    WM_HOTKEY = 0x0312
    PM_REMOVE = 0x0001
    MOD_ALT = 0x0001
    MOD_CONTROL = 0x0002
    MOD_SHIFT = 0x0004
    VK_F12 = 0x7B
    HOTKEY_ID = 0x4647

    def __init__(self):
        if os.name != "nt":
            raise RuntimeError("The Win32 fullscreen backend requires Windows")
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._set_signatures()

    def _set_signatures(self) -> None:
        u = self.user32
        k = self.kernel32
        enum_callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        u.EnumWindows.argtypes = [enum_callback, wintypes.LPARAM]
        u.EnumWindows.restype = wintypes.BOOL
        u.IsWindow.argtypes = [wintypes.HWND]
        u.IsWindow.restype = wintypes.BOOL
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.IsWindowVisible.restype = wintypes.BOOL
        u.IsIconic.argtypes = [wintypes.HWND]
        u.IsIconic.restype = wintypes.BOOL
        u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u.GetWindowTextLengthW.restype = ctypes.c_int
        u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.GetWindowTextW.restype = ctypes.c_int
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        u.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
        u.GetWindow.restype = wintypes.HWND
        u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
        u.GetWindowRect.restype = wintypes.BOOL
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.ShowWindow.restype = wintypes.BOOL
        u.SetForegroundWindow.argtypes = [wintypes.HWND]
        u.SetForegroundWindow.restype = wintypes.BOOL
        u.SetWindowPos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        u.SetWindowPos.restype = wintypes.BOOL
        u.GetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(_WINDOWPLACEMENT)]
        u.GetWindowPlacement.restype = wintypes.BOOL
        u.SetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(_WINDOWPLACEMENT)]
        u.SetWindowPlacement.restype = wintypes.BOOL
        u.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        u.MonitorFromWindow.restype = wintypes.HANDLE
        u.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MONITORINFO)]
        u.GetMonitorInfoW.restype = wintypes.BOOL
        u.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        u.RegisterHotKey.restype = wintypes.BOOL
        u.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        u.UnregisterHotKey.restype = wintypes.BOOL
        u.PeekMessageW.argtypes = [
            ctypes.POINTER(_MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
            wintypes.UINT,
        ]
        u.PeekMessageW.restype = wintypes.BOOL

        # Get/SetWindowLongPtr are 64-bit exports; 32-bit Windows uses LongW.
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self._get_long = u.GetWindowLongPtrW
            self._set_long = u.SetWindowLongPtrW
        else:
            self._get_long = u.GetWindowLongW
            self._set_long = u.SetWindowLongW
        self._get_long.argtypes = [wintypes.HWND, ctypes.c_int]
        self._get_long.restype = ctypes.c_ssize_t
        self._set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        self._set_long.restype = ctypes.c_ssize_t

        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE
        k.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        k.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.CloseHandle.restype = wintypes.BOOL

    @staticmethod
    def _rect_tuple(rect: _RECT) -> tuple[int, int, int, int]:
        return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)

    def _title(self, hwnd: int) -> str:
        length = self.user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buffer = ctypes.create_unicode_buffer(length + 1)
        self.user32.GetWindowTextW(hwnd, buffer, length + 1)
        return buffer.value

    def _process_name(self, pid: int) -> str:
        handle = self.kernel32.OpenProcess(
            self.PROCESS_QUERY_LIMITED_INFORMATION, False, pid
        )
        if not handle:
            return ""
        try:
            buffer = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buffer))
            if not self.kernel32.QueryFullProcessImageNameW(
                handle, 0, buffer, ctypes.byref(size)
            ):
                return ""
            return Path(buffer.value).name.lower()
        finally:
            self.kernel32.CloseHandle(handle)

    def find_window(
        self, process_name: str, title_contains: str, excluded_hwnds: set[int]
    ) -> Optional[int]:
        # Tk's winfo_id() is a child wrapper on Windows.  Exclude both the
        # supplied handle and its actual top-level window.
        excluded = set(excluded_hwnds)
        excluded.update(self.root_window(hwnd) for hwnd in excluded_hwnds)
        candidates: list[tuple[int, int]] = []
        callback_type = ctypes.WINFUNCTYPE(
            wintypes.BOOL, wintypes.HWND, wintypes.LPARAM
        )

        def visit(hwnd, _lparam):
            try:
                hwnd_int = int(hwnd)
                if hwnd_int in excluded or not self.user32.IsWindowVisible(hwnd):
                    return True
                if self.user32.GetWindow(hwnd, self.GW_OWNER):
                    return True
                ex_style = self._get_long(hwnd, self.GWL_EXSTYLE)
                if ex_style & self.WS_EX_TOOLWINDOW:
                    return True
                title = self._title(hwnd)
                if not title or title_contains not in title.casefold():
                    return True
                pid = wintypes.DWORD()
                self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if not pid.value or self._process_name(pid.value) != process_name:
                    return True
                rect = _RECT()
                if not self.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                    return True
                area = max(0, rect.right - rect.left) * max(0, rect.bottom - rect.top)
                candidates.append((area, hwnd_int))
            except Exception:
                pass
            return True

        callback = callback_type(visit)
        if not self.user32.EnumWindows(callback, 0):
            # EnumWindows also returns False when the callback fails; candidates
            # collected so far are still safer than choosing an arbitrary window.
            logger.debug("EnumWindows did not complete: %s", ctypes.get_last_error())
        if not candidates:
            return None
        candidates.sort(reverse=True)
        return candidates[0][1]

    def root_window(self, hwnd: int) -> int:
        """Resolve wrappers such as Tk winfo_id() to the Win32 top-level HWND."""
        if not self.user32.IsWindow(hwnd):
            return int(hwnd)
        get_ancestor = self.user32.GetAncestor
        get_ancestor.argtypes = [wintypes.HWND, wintypes.UINT]
        get_ancestor.restype = wintypes.HWND
        root = int(get_ancestor(hwnd, 2) or 0)  # GA_ROOT = 2
        return root or int(hwnd)

    def is_window(self, hwnd: int) -> bool:
        return bool(self.user32.IsWindow(hwnd))

    def is_topmost(self, hwnd: int) -> bool:
        hwnd = self.root_window(hwnd)
        return bool(int(self._get_long(hwnd, self.GWL_EXSTYLE)) & self.WS_EX_TOPMOST)

    def keep_on_top(self, hwnd: int) -> bool:
        """Raise a visibility exception without moving, resizing or activating it."""
        hwnd = self.root_window(hwnd)
        if not self.user32.IsWindow(hwnd):
            return False
        return bool(
            self.user32.SetWindowPos(
                hwnd,
                self.HWND_TOPMOST,
                0,
                0,
                0,
                0,
                self.SWP_NOMOVE
                | self.SWP_NOSIZE
                | self.SWP_NOACTIVATE
                | self.SWP_SHOWWINDOW,
            )
        )

    def restore_topmost(self, hwnd: int, topmost: bool) -> None:
        hwnd = self.root_window(hwnd)
        if not self.user32.IsWindow(hwnd):
            return
        self.user32.SetWindowPos(
            hwnd,
            self.HWND_TOPMOST if topmost else self.HWND_NOTOPMOST,
            0,
            0,
            0,
            0,
            self.SWP_NOMOVE | self.SWP_NOSIZE | self.SWP_NOACTIVATE,
        )

    def activate_window(self, hwnd: int) -> bool:
        """Give the player keyboard/mouse focus after FocusGuard starts it."""
        if not self.user32.IsWindow(hwnd):
            return False
        if self.user32.IsIconic(hwnd):
            self.user32.ShowWindow(hwnd, self.SW_RESTORE)
        return bool(self.user32.SetForegroundWindow(hwnd))

    def keep_player_controls_above(self, hwnd: int) -> None:
        """Keep visible owned player windows above the video, without resizing them."""
        player_pid = wintypes.DWORD()
        self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(player_pid))
        if not player_pid.value:
            return
        controls: list[int] = []
        callback_type = ctypes.WINFUNCTYPE(
            wintypes.BOOL, wintypes.HWND, wintypes.LPARAM
        )

        def visit(candidate, _lparam):
            try:
                candidate_int = int(candidate)
                if candidate_int == hwnd or not self.user32.IsWindowVisible(candidate):
                    return True
                owner = int(self.user32.GetWindow(candidate, self.GW_OWNER) or 0)
                if owner != hwnd:
                    return True
                pid = wintypes.DWORD()
                self.user32.GetWindowThreadProcessId(candidate, ctypes.byref(pid))
                if pid.value != player_pid.value:
                    return True
                style = int(self._get_long(candidate, self.GWL_STYLE))
                if style & self.WS_CHILD:
                    return True
                rect = _RECT()
                if not self.user32.GetWindowRect(candidate, ctypes.byref(rect)):
                    return True
                if rect.right <= rect.left or rect.bottom <= rect.top:
                    return True
                controls.append(candidate_int)
            except Exception:
                pass
            return True

        callback = callback_type(visit)
        self.user32.EnumWindows(callback, 0)
        flags = (
            self.SWP_NOMOVE
            | self.SWP_NOSIZE
            | self.SWP_NOACTIVATE
            | self.SWP_SHOWWINDOW
        )
        # EnumWindows returns top-to-bottom order.  Reinserting in that same
        # order directly above the owner preserves the controls' relative order.
        for control in controls:
            self.user32.SetWindowPos(control, hwnd, 0, 0, 0, 0, flags)

    def capture_window(self, hwnd: int) -> WindowSnapshot:
        rect = _RECT()
        if not self.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            raise ctypes.WinError(ctypes.get_last_error())
        placement = _WINDOWPLACEMENT()
        placement.length = ctypes.sizeof(placement)
        if not self.user32.GetWindowPlacement(hwnd, ctypes.byref(placement)):
            placement = None
        monitor = _MONITORINFO()
        monitor.cbSize = ctypes.sizeof(monitor)
        monitor_handle = self.user32.MonitorFromWindow(
            hwnd, self.MONITOR_DEFAULTTONEAREST
        )
        if not self.user32.GetMonitorInfoW(monitor_handle, ctypes.byref(monitor)):
            raise ctypes.WinError(ctypes.get_last_error())
        return WindowSnapshot(
            style=int(self._get_long(hwnd, self.GWL_STYLE)),
            ex_style=int(self._get_long(hwnd, self.GWL_EXSTYLE)),
            rect=self._rect_tuple(rect),
            monitor_rect=self._rect_tuple(monitor.rcMonitor),
            placement=placement,
        )

    def is_fullscreen(self, hwnd: int, snapshot: WindowSnapshot) -> bool:
        rect = _RECT()
        if not self.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return False
        current = self._rect_tuple(rect)
        close_enough = all(
            abs(actual - expected) <= 2
            for actual, expected in zip(current, snapshot.monitor_rect)
        )
        style = int(self._get_long(hwnd, self.GWL_STYLE))
        ex_style = int(self._get_long(hwnd, self.GWL_EXSTYLE))
        return bool(
            close_enough
            and not style & (self.WS_CAPTION | self.WS_THICKFRAME)
            and ex_style & self.WS_EX_TOPMOST
            and not self.user32.IsIconic(hwnd)
        )

    def _set_long_checked(self, hwnd: int, index: int, value: int) -> bool:
        ctypes.set_last_error(0)
        result = self._set_long(hwnd, index, value)
        error = ctypes.get_last_error()
        return not (result == 0 and error)

    def apply_fullscreen(self, hwnd: int, snapshot: WindowSnapshot) -> bool:
        try:
            if self.user32.IsIconic(hwnd):
                self.user32.ShowWindow(hwnd, self.SW_RESTORE)
            style = int(self._get_long(hwnd, self.GWL_STYLE))
            style &= ~(self.WS_CAPTION | self.WS_THICKFRAME)
            if not self._set_long_checked(hwnd, self.GWL_STYLE, style):
                return False
            left, top, right, bottom = snapshot.monitor_rect
            return bool(
                self.user32.SetWindowPos(
                    hwnd,
                    self.HWND_TOPMOST,
                    left,
                    top,
                    right - left,
                    bottom - top,
                    # The user explicitly started fullscreen focus.  Allow this
                    # SetWindowPos to activate the player so its controls work;
                    # restore_window still uses SWP_NOACTIVATE on exit.
                    self.SWP_FRAMECHANGED | self.SWP_SHOWWINDOW,
                )
            )
        except Exception:
            logger.debug("SetWindowPos fullscreen failed", exc_info=True)
            return False

    def restore_window(self, hwnd: int, snapshot: WindowSnapshot) -> None:
        if not self.user32.IsWindow(hwnd):
            return
        self._set_long_checked(hwnd, self.GWL_STYLE, snapshot.style)
        self._set_long_checked(hwnd, self.GWL_EXSTYLE, snapshot.ex_style)
        if snapshot.placement is not None:
            self.user32.SetWindowPlacement(hwnd, ctypes.byref(snapshot.placement))
            self.user32.SetWindowPos(
                hwnd,
                self.HWND_TOPMOST if snapshot.topmost else self.HWND_NOTOPMOST,
                0,
                0,
                0,
                0,
                self.SWP_NOMOVE
                | self.SWP_NOSIZE
                | self.SWP_NOACTIVATE
                | self.SWP_FRAMECHANGED,
            )
        else:
            left, top, right, bottom = snapshot.rect
            self.user32.SetWindowPos(
                hwnd,
                self.HWND_TOPMOST if snapshot.topmost else self.HWND_NOTOPMOST,
                left,
                top,
                right - left,
                bottom - top,
                self.SWP_FRAMECHANGED | self.SWP_NOACTIVATE,
            )

    def register_emergency_hotkey(self) -> bool:
        modifiers = self.MOD_CONTROL | self.MOD_ALT | self.MOD_SHIFT
        if not self.user32.RegisterHotKey(
            None, self.HOTKEY_ID, modifiers, self.VK_F12
        ):
            logger.warning(
                "RegisterHotKey failed with Win32 error %s", ctypes.get_last_error()
            )
            return False
        return True

    def poll_emergency_hotkey(self) -> bool:
        message = _MSG()
        if self.user32.PeekMessageW(
            ctypes.byref(message),
            None,
            self.WM_HOTKEY,
            self.WM_HOTKEY,
            self.PM_REMOVE,
        ):
            return message.wParam == self.HOTKEY_ID
        return False

    def unregister_emergency_hotkey(self) -> None:
        self.user32.UnregisterHotKey(None, self.HOTKEY_ID)
