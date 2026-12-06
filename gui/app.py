"""Main GUI for FocusGuard using CustomTkinter."""
from __future__ import annotations

import logging
import os
import sys
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import messagebox
from typing import Optional

# Insert project root so core can be imported when running as script.
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    import customtkinter as ctk
except ImportError:
    # Fallback to plain tkinter if customtkinter is missing.
    ctk = None

from core.config import (
    FOCUS_MODE_FULLSCREEN,
    FOCUS_MODE_WHITELIST,
    ConfigManager,
    Session,
)
from core.timer import FocusTimer, TimerState
from core.process_guard import ProcessGuard
from core.web_guard import WebGuard
from core.fullscreen_guard import EMERGENCY_HOTKEY, FullscreenGuard
from gui.stats_chart import SessionBarChart

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

if ctk:
    ctk.set_appearance_mode("System")
    ctk.set_default_color_theme("green")
    BaseFrame = ctk.CTkFrame
    BaseButton = ctk.CTkButton
    BaseLabel = ctk.CTkLabel
    BaseEntry = ctk.CTkEntry
    BaseSwitch = ctk.CTkSwitch
    BaseTabview = ctk.CTkTabview
    BaseProgress = ctk.CTkProgressBar
else:
    BaseFrame = tk.Frame
    BaseButton = tk.Button
    BaseLabel = tk.Label
    BaseEntry = tk.Entry
    BaseSwitch = tk.Checkbutton
    BaseTabview = tk.Notebook
    BaseProgress = tk.Progressbar


class EditableList(BaseFrame):
    """A label + listbox + entry + add/remove widget."""

    def __init__(self, master, title: str, items: list[str], **kwargs):
        super().__init__(master, **kwargs)
        self.items = list(items)
        self.title = title
        self._build()

    def _build(self):
        BaseLabel(self, text=self.title, font=("Segoe UI", 14, "bold")).pack(anchor="w", pady=(0, 6))

        list_frame = BaseFrame(self)
        list_frame.pack(fill="both", expand=True)

        if ctk:
            self.listbox = tk.Listbox(
                list_frame, font=("Segoe UI", 12), selectmode="single",
                bg="#2b2b2b", fg="#ffffff", highlightthickness=0, borderwidth=0,
            )
        else:
            self.listbox = tk.Listbox(list_frame, font=("Segoe UI", 12), selectmode="single")
        self.listbox.pack(side="left", fill="both", expand=True, padx=(0, 6))

        scrollbar = tk.Scrollbar(list_frame, command=self.listbox.yview)
        scrollbar.pack(side="right", fill="y")
        self.listbox.config(yscrollcommand=scrollbar.set)

        controls = BaseFrame(self)
        controls.pack(fill="x", pady=(6, 0))

        self.entry = BaseEntry(controls, placeholder_text="输入后按添加" if ctk else "")
        self.entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.entry.bind("<Return>", lambda e: self.add())

        BaseButton(controls, text="添加", width=60, command=self.add).pack(side="left", padx=(0, 6))
        BaseButton(controls, text="删除", width=60, command=self.remove).pack(side="left")

        self._refresh()

    def _refresh(self):
        self.listbox.delete(0, "end")
        for item in self.items:
            self.listbox.insert("end", item)

    def add(self):
        text = self.entry.get().strip()
        if not text:
            return
        if text not in self.items:
            self.items.append(text)
            self._refresh()
        self.entry.delete(0, "end")

    def remove(self):
        selection = self.listbox.curselection()
        if not selection:
            return
        index = selection[0]
        self.items.pop(index)
        self._refresh()

    def get_items(self) -> list[str]:
        return list(self.items)

    def set_items(self, items: list[str]):
        self.items = list(items)
        self._refresh()


class FocusGuardApp:
    def __init__(self, config_manager: Optional[ConfigManager] = None):
        # Injectable configuration keeps UI smoke tests away from real user data.
        self.config = config_manager or ConfigManager()
        self.timer = FocusTimer(self.config.config.focus_duration)
        self.process_guard: Optional[ProcessGuard] = None
        self.web_guard: Optional[WebGuard] = None
        self.fullscreen_guard: Optional[FullscreenGuard] = None
        self._blocked_apps = 0
        self._blocked_websites = 0
        self._closing = False

        self._build_ui()
        self.timer.register_tick(self._on_tick)
        self.timer.register_finish(self._on_finish)

    def _build_ui(self):
        if ctk:
            self.root = ctk.CTk()
        else:
            self.root = tk.Tk()
        self.root.title("FocusGuard · 专注守卫")
        self.root.geometry("800x680")
        self.root.minsize(640, 560)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        # Header
        header = BaseFrame(self.root)
        header.pack(fill="x", padx=16, pady=(16, 8))
        BaseLabel(header, text="FocusGuard", font=("Segoe UI", 22, "bold")).pack(side="left")
        self.status_label = BaseLabel(header, text="准备就绪", font=("Segoe UI", 12))
        self.status_label.pack(side="right")

        # Tabs
        if ctk:
            self.tabs = BaseTabview(self.root)
            self.tabs.pack(fill="both", expand=True, padx=16, pady=8)
            self.tab_timer = self.tabs.add("⏱ 专注计时")
            self.tab_whitelist = self.tabs.add("📋 白名单")
            self.tab_stats = self.tabs.add("📊 统计")
            self.tab_settings = self.tabs.add("⚙️ 设置")
        else:
            self.tabs = BaseTabview(self.root)
            self.tabs.pack(fill="both", expand=True, padx=16, pady=8)
            self.tab_timer = tk.Frame(self.tabs)
            self.tab_whitelist = tk.Frame(self.tabs)
            self.tab_stats = tk.Frame(self.tabs)
            self.tab_settings = tk.Frame(self.tabs)
            self.tabs.add(self.tab_timer, text="专注计时")
            self.tabs.add(self.tab_whitelist, text="白名单")
            self.tabs.add(self.tab_stats, text="统计")
            self.tabs.add(self.tab_settings, text="设置")

        self._build_timer_tab()
        self._build_whitelist_tab()
        self._build_stats_tab()
        self._build_settings_tab()

    def _build_timer_tab(self):
        frame = BaseFrame(self.tab_timer)
        frame.pack(fill="both", expand=True)

        self._mode_labels = {
            FOCUS_MODE_WHITELIST: "App/网页白名单",
            FOCUS_MODE_FULLSCREEN: "网课全屏专注",
        }
        self._mode_values = {label: mode for mode, label in self._mode_labels.items()}
        mode_bar = BaseFrame(frame)
        mode_bar.pack(fill="x", padx=12, pady=(12, 4))
        BaseLabel(mode_bar, text="专注模式：", font=("Segoe UI", 13, "bold")).pack(side="left")
        self.mode_var = tk.StringVar(
            value=self._mode_labels.get(
                self.config.config.focus_mode, self._mode_labels[FOCUS_MODE_WHITELIST]
            )
        )
        self.mode_radios = []
        if ctk:
            self.mode_selector = ctk.CTkSegmentedButton(
                mode_bar,
                values=list(self._mode_labels.values()),
                variable=self.mode_var,
                command=self._on_mode_change,
            )
            self.mode_selector.pack(side="left", padx=10)
        else:
            self.mode_selector = None
            for mode, label in self._mode_labels.items():
                radio = tk.Radiobutton(
                    mode_bar,
                    text=label,
                    value=label,
                    variable=self.mode_var,
                    command=self._on_mode_change,
                )
                radio.pack(side="left", padx=4)
                self.mode_radios.append(radio)

        self.player_panel = BaseFrame(frame)
        player_row = BaseFrame(self.player_panel)
        player_row.pack(fill="x", pady=2)
        BaseLabel(player_row, text="播放器进程名：").pack(side="left")
        self.player_entry = BaseEntry(player_row, width=230)
        self.player_entry.insert(0, self.config.config.fullscreen_player)
        self.player_entry.pack(side="left", padx=6)
        BaseLabel(player_row, text="如 vlc.exe / PotPlayerMini64.exe").pack(side="left")

        title_row = BaseFrame(self.player_panel)
        title_row.pack(fill="x", pady=2)
        BaseLabel(title_row, text="窗口标题包含：").pack(side="left")
        self.player_title_entry = BaseEntry(title_row, width=230)
        self.player_title_entry.insert(0, self.config.config.fullscreen_title)
        self.player_title_entry.pack(side="left", padx=6)
        BaseLabel(title_row, text="可选，建议填写以避免误匹配").pack(side="left")

        self.fullscreen_status_label = BaseLabel(
            self.player_panel,
            text=f"不关闭其他程序；暂停/停止/关闭会恢复窗口。紧急退出：{EMERGENCY_HOTKEY}",
            font=("Segoe UI", 11),
            justify="left",
        )
        self.fullscreen_status_label.pack(anchor="w", pady=(4, 0))

        self.timer_label = BaseLabel(
            frame, text=f"{self.config.config.focus_duration:02d}:00", font=("Segoe UI", 56, "bold")
        )
        self.timer_label.pack(pady=(14, 8))

        self.progress = BaseProgress(frame, width=360)
        if ctk:
            self.progress.set(1.0)
        else:
            self.progress["value"] = 100
        self.progress.pack(pady=(0, 14))

        controls = BaseFrame(frame)
        controls.pack()

        self.start_btn = BaseButton(controls, text="开始专注", width=105, command=self._start)
        self.start_btn.pack(side="left", padx=5)

        self.pause_btn = BaseButton(controls, text="暂停", width=95, command=self._pause, state="disabled")
        self.pause_btn.pack(side="left", padx=5)

        self.stop_btn = BaseButton(controls, text="停止", width=95, command=self._stop, state="disabled")
        self.stop_btn.pack(side="left", padx=5)

        self.emergency_btn = BaseButton(
            controls, text="紧急退出", width=105, command=self._emergency_exit, state="disabled"
        )
        self.emergency_btn.pack(side="left", padx=5)

        dur_frame = BaseFrame(frame)
        dur_frame.pack(pady=(16, 0))
        BaseLabel(dur_frame, text="专注时长（分钟）：").pack(side="left")
        self.duration_entry = BaseEntry(dur_frame, width=60)
        self.duration_entry.insert(0, str(self.config.config.focus_duration))
        self.duration_entry.pack(side="left", padx=6)
        BaseButton(dur_frame, text="应用", width=60, command=self._apply_duration).pack(side="left")
        self._on_mode_change()

    def _build_whitelist_tab(self):
        container = BaseFrame(self.tab_whitelist)
        container.pack(fill="both", expand=True, padx=8, pady=8)

        left = EditableList(container, "允许运行的 App（进程名，如 chrome.exe）", self.config.config.whitelist_apps)
        left.pack(side="left", fill="both", expand=True, padx=(0, 8))
        self.app_list = left

        right = EditableList(container, "允许访问的网站（域名，如 google.com）", self.config.config.whitelist_websites)
        right.pack(side="right", fill="both", expand=True)
        self.web_list = right

        BaseLabel(
            self.tab_whitelist,
            text="提示：白名单为空时不会拦截任何程序或网站。",
            font=("Segoe UI", 11), text_color=("gray", "gray") if ctk else None,
        ).pack(anchor="w", padx=8, pady=(0, 8))

    def _build_stats_tab(self):
        container = BaseFrame(self.tab_stats)
        container.pack(fill="both", expand=True, padx=10, pady=10)
        toolbar = BaseFrame(container)
        toolbar.pack(fill="x")
        self.stats_label = BaseLabel(
            toolbar,
            text=self._stats_text(),
            font=("Segoe UI", 13),
            justify="left",
        )
        self.stats_label.pack(side="left", anchor="nw", padx=6, pady=6)
        BaseButton(toolbar, text="刷新统计", width=90, command=self._refresh_stats).pack(
            side="right", anchor="ne", padx=6, pady=6
        )

        dark = bool(ctk and ctk.get_appearance_mode() == "Dark")
        self.stats_chart = SessionBarChart(
            container,
            background="#2b2b2b" if dark else "#f7f7f7",
            foreground="#f2f2f2" if dark else "#303030",
            muted="#b0b0b0" if dark else "#707070",
            grid="#444444" if dark else "#dedede",
        )
        self.stats_chart.pack(fill="both", expand=True, padx=6, pady=(4, 6))
        self.stats_chart.set_sessions(self.config.config.sessions)

    def _refresh_stats(self):
        self.stats_label.configure(text=self._stats_text())
        self.stats_chart.set_sessions(self.config.config.sessions)

    def _build_settings_tab(self):
        frame = BaseFrame(self.tab_settings)
        frame.pack(fill="both", expand=True, padx=16, pady=16)

        self.strict_var = tk.BooleanVar(value=self.config.config.strict_mode)
        if ctk:
            self.strict_switch = BaseSwitch(
                frame, text="严格模式（专注中禁止暂停/停止）",
                variable=self.strict_var, onvalue=True, offvalue=False,
            )
        else:
            self.strict_switch = BaseSwitch(
                frame, text="严格模式（专注中禁止暂停/停止）",
                variable=self.strict_var,
            )
        self.strict_switch.pack(anchor="w", pady=6)

        self.autostart_var = tk.BooleanVar(value=self.config.config.autostart)
        if ctk:
            self.autostart_switch = BaseSwitch(
                frame, text="开机自动启动",
                variable=self.autostart_var, onvalue=True, offvalue=False,
            )
        else:
            self.autostart_switch = BaseSwitch(
                frame, text="开机自动启动",
                variable=self.autostart_var,
            )
        self.autostart_switch.pack(anchor="w", pady=6)

        port_frame = BaseFrame(frame)
        port_frame.pack(anchor="w", pady=(12, 0))
        BaseLabel(port_frame, text="本地代理端口：").pack(side="left")
        self.port_entry = BaseEntry(port_frame, width=80)
        self.port_entry.insert(0, str(self.config.config.proxy_port))
        self.port_entry.pack(side="left", padx=6)

        BaseButton(frame, text="保存设置", command=self._save_settings).pack(anchor="w", pady=(16, 0))

    def _stats_text(self) -> str:
        sessions = self.config.config.sessions
        total = len(sessions)
        completed = sum(1 for s in sessions if s.get("completed"))
        total_minutes = sum(s.get("duration_minutes", 0) for s in sessions)
        blocked_apps = sum(s.get("blocked_apps", 0) for s in sessions)
        blocked_web = sum(s.get("blocked_websites", 0) for s in sessions)
        return (
            f"总专注次数：{total}\n"
            f"完成次数：{completed}\n"
            f"总专注时长：{total_minutes} 分钟\n"
            f"累计拦截 App：{blocked_apps} 次\n"
            f"累计拦截网站：{blocked_web} 次"
        )

    def _selected_mode(self) -> str:
        return self._mode_values.get(self.mode_var.get(), FOCUS_MODE_WHITELIST)

    def _on_mode_change(self, _value=None):
        if self._selected_mode() == FOCUS_MODE_FULLSCREEN:
            self.player_panel.pack(
                fill="x", padx=18, pady=(2, 0), before=self.timer_label
            )
        else:
            self.player_panel.pack_forget()

    def _save_focus_mode(self):
        self.config.config.focus_mode = self._selected_mode()
        self.config.config.fullscreen_player = self.player_entry.get().strip()
        self.config.config.fullscreen_title = self.player_title_entry.get().strip()

    def _on_fullscreen_status(self, text: str):
        self._ui(self._apply_fullscreen_status, text)

    def _apply_fullscreen_status(self, text: str):
        if not self._closing:
            self.fullscreen_status_label.configure(text=text)

    def _ui(self, func, *args):
        """Marshal a callback onto the Tk main thread.

        Timer ticks and guard callbacks arrive from worker threads; touching Tk
        widgets off the main thread can abort the whole process.
        """
        try:
            self.root.after(0, lambda: func(*args))
        except (tk.TclError, RuntimeError):
            # Window already destroyed; nothing left to update.
            pass

    def _on_tick(self, tick):
        self._ui(self._apply_tick, tick)

    def _apply_tick(self, tick):
        minutes, seconds = divmod(tick.remaining_seconds, 60)
        self.timer_label.configure(text=f"{minutes:02d}:{seconds:02d}")
        progress = tick.remaining_seconds / tick.total_seconds if tick.total_seconds else 0
        if ctk:
            self.progress.set(progress)
        else:
            self.progress["value"] = progress * 100

    def _on_finish(self):
        self._ui(self._apply_finish)

    def _apply_finish(self):
        self._stop_guards(save_session=True, completed=True)
        messagebox.showinfo("FocusGuard", "专注时间结束！休息一下吧。")
        self._reset_ui()

    def _start(self):
        try:
            minutes = int(self.duration_entry.get())
        except ValueError:
            messagebox.showerror("输入错误", "请输入有效的专注时长")
            return
        if minutes <= 0:
            messagebox.showerror("输入错误", "专注时长必须大于 0")
            return

        self._save_focus_mode()
        mode = self.config.config.focus_mode
        if mode == FOCUS_MODE_FULLSCREEN and not self.config.config.fullscreen_player:
            messagebox.showerror("网课全屏专注", "请填写播放器进程名，例如 vlc.exe")
            return

        self._save_whitelists()
        self.config.config.focus_duration = minutes
        self.timer.set_duration(minutes)

        self._blocked_apps = 0
        self._blocked_websites = 0

        if mode == FOCUS_MODE_FULLSCREEN:
            # Deliberately do not create ProcessGuard or WebGuard in this mode:
            # background apps stay alive and the system proxy remains untouched.
            self.fullscreen_guard = FullscreenGuard(
                process_name=self.config.config.fullscreen_player,
                title_contains=self.config.config.fullscreen_title,
                on_emergency=self._on_fullscreen_emergency,
                on_status=self._on_fullscreen_status,
                excluded_hwnds={self.root.winfo_id()},
            )
            try:
                started = self.fullscreen_guard.start()
            except Exception as exc:
                logger.exception("Failed to start fullscreen guard")
                self.fullscreen_guard.stop()
                self.fullscreen_guard = None
                messagebox.showerror("全屏守护启动失败", str(exc))
                return
            if not started:
                self.fullscreen_guard = None
                messagebox.showerror(
                    "全屏守护启动失败",
                    f"无法注册全局紧急热键 {EMERGENCY_HOTKEY}，或当前系统不受支持。\n"
                    "为避免无法退出，本次专注尚未开始。",
                )
                return
        else:
            self.process_guard = ProcessGuard(
                whitelist=set(self.config.config.whitelist_apps),
                protected=set(self.config.config.protected_apps),
                on_blocked=self._on_app_blocked,
            )
            self.process_guard.start()

            self.web_guard = WebGuard(
                host=self.config.config.proxy_host,
                port=self.config.config.proxy_port,
                whitelist=set(self.config.config.whitelist_websites),
                on_blocked=self._on_web_blocked,
            )
            try:
                self.web_guard.start()
            except Exception as e:
                messagebox.showwarning("网页拦截启动失败", str(e))
                self.web_guard = None

        self.timer.start()
        self._update_ui_state("running")
        if mode == FOCUS_MODE_FULLSCREEN:
            self.status_label.configure(text="网课全屏专注中 · 其他程序继续运行")
        else:
            self.status_label.configure(text="专注中 · App/网页白名单已启用")
        logger.info("Focus session started for %d minutes in %s mode", minutes, mode)

    def _pause(self):
        if self.config.config.strict_mode:
            messagebox.showwarning("严格模式", "当前处于严格模式，无法暂停")
            return
        self.timer.pause()
        if self.process_guard:
            self.process_guard.stop()
        if self.web_guard:
            self.web_guard.stop()
        if self.fullscreen_guard:
            self.fullscreen_guard.stop()
        self._update_ui_state("paused")
        if self.config.config.focus_mode == FOCUS_MODE_FULLSCREEN:
            self.status_label.configure(text="已暂停 · 播放器原窗口状态已恢复")
        else:
            self.status_label.configure(text="已暂停")

    def _resume(self):
        if self.config.config.focus_mode == FOCUS_MODE_FULLSCREEN:
            if not self.fullscreen_guard or not self.fullscreen_guard.start():
                messagebox.showerror(
                    "全屏守护启动失败", "无法安全恢复全屏守护，计时仍保持暂停。"
                )
                return
        else:
            if self.web_guard:
                self.web_guard.start()
            if self.process_guard:
                self.process_guard.start()
        self.timer.resume()
        self._update_ui_state("running")
        if self.config.config.focus_mode == FOCUS_MODE_FULLSCREEN:
            self.status_label.configure(text="网课全屏专注中 · 其他程序继续运行")
        else:
            self.status_label.configure(text="专注中")

    def _stop(self):
        if self.config.config.strict_mode and self.timer.get_tick().state == TimerState.RUNNING:
            messagebox.showwarning("严格模式", "当前处于严格模式，无法提前停止")
            return
        self._stop_guards(save_session=True, completed=False)
        self.timer.stop()
        self._reset_ui()
        self.status_label.configure(text="已停止")

    def _on_fullscreen_emergency(self):
        self._ui(self._emergency_exit)

    def _emergency_exit(self):
        """Always available in fullscreen mode, including in strict mode."""
        state = self.timer.get_tick().state
        active = state in (TimerState.RUNNING, TimerState.PAUSED)
        if not active and not self.fullscreen_guard:
            return
        self._stop_guards(save_session=active, completed=False)
        self.timer.stop()
        self._reset_ui()
        self.status_label.configure(text="已紧急退出 · 播放器原窗口状态已恢复")
        logger.info("Fullscreen focus session ended through emergency exit")

    def _stop_guards(self, save_session: bool, completed: bool):
        if self.fullscreen_guard:
            self.fullscreen_guard.stop()
            self.fullscreen_guard = None
        if self.process_guard:
            self.process_guard.stop()
            self.process_guard = None
        if self.web_guard:
            self.web_guard.stop()
            self.web_guard = None
        if save_session:
            session = Session(
                started_at=datetime.now().isoformat(),
                duration_minutes=self.timer.duration_minutes,
                completed=completed,
                blocked_apps=self._blocked_apps,
                blocked_websites=self._blocked_websites,
            )
            self.config.add_session(session)
            self._refresh_stats()

    def _reset_ui(self):
        self._update_ui_state("idle")
        self.timer_label.configure(text=f"{self.config.config.focus_duration:02d}:00")
        if ctk:
            self.progress.set(1.0)
        else:
            self.progress["value"] = 100

    def _update_ui_state(self, state: str):
        fullscreen = self.config.config.focus_mode == FOCUS_MODE_FULLSCREEN
        if state == "running":
            self.start_btn.configure(state="disabled")
            self.pause_btn.configure(state="normal", text="暂停", command=self._pause)
            self.stop_btn.configure(state="normal")
            self.duration_entry.configure(state="disabled")
            self.emergency_btn.configure(state="normal" if fullscreen else "disabled")
            self._set_mode_controls("disabled")
        elif state == "paused":
            self.start_btn.configure(state="disabled")
            self.pause_btn.configure(state="normal", text="继续", command=self._resume)
            self.stop_btn.configure(state="normal")
            self.emergency_btn.configure(state="normal" if fullscreen else "disabled")
            self._set_mode_controls("disabled")
        else:
            self.start_btn.configure(state="normal")
            self.pause_btn.configure(state="disabled", text="暂停")
            self.stop_btn.configure(state="disabled")
            self.emergency_btn.configure(state="disabled")
            self.duration_entry.configure(state="normal")
            self._set_mode_controls("normal")

    def _set_mode_controls(self, state: str):
        if self.mode_selector:
            self.mode_selector.configure(state=state)
        for radio in self.mode_radios:
            radio.configure(state=state)
        self.player_entry.configure(state=state)
        self.player_title_entry.configure(state=state)

    def _on_app_blocked(self, name: str, pid: int):
        self._ui(self._apply_app_blocked, name, pid)

    def _apply_app_blocked(self, name: str, pid: int):
        self._blocked_apps += 1
        self.status_label.configure(text=f"已关闭：{name}")

    def _on_web_blocked(self, host: str):
        self._ui(self._apply_web_blocked, host)

    def _apply_web_blocked(self, host: str):
        self._blocked_websites += 1
        self.status_label.configure(text=f"已拦截：{host}")

    def _save_whitelists(self):
        self.config.config.whitelist_apps = self.app_list.get_items()
        self.config.config.whitelist_websites = self.web_list.get_items()
        self.config.save()

    def _apply_duration(self):
        try:
            minutes = int(self.duration_entry.get())
            if minutes > 0:
                self.config.config.focus_duration = minutes
                self.timer.set_duration(minutes)
                self.config.save()
                self.timer_label.configure(text=f"{minutes:02d}:00")
        except ValueError:
            messagebox.showerror("输入错误", "请输入有效的数字")

    def _save_settings(self):
        self.config.config.strict_mode = self.strict_var.get()
        self.config.config.autostart = self.autostart_var.get()
        try:
            port = int(self.port_entry.get())
            if 1024 <= port <= 65535:
                self.config.config.proxy_port = port
            else:
                raise ValueError
        except ValueError:
            messagebox.showerror("输入错误", "代理端口必须是 1024-65535 之间的数字")
            return
        self.config.save()
        messagebox.showinfo("设置", "设置已保存")

    def _on_close(self):
        """Keep the application itself running when X or Alt+F4 is used.

        This lock is deliberately independent of the focus timer and strict
        mode.  Existing pause/stop/emergency controls keep their old behavior.
        """
        logger.info("Ignored main-window close request; FocusGuard remains running")

    def run(self):
        try:
            self.root.mainloop()
        finally:
            # Also clean up if mainloop exits through a non-standard path.
            if not self._closing:
                self._closing = True
                self._stop_guards(save_session=False, completed=False)
                self.timer.stop()


def main():
    app = FocusGuardApp()
    app.run()


if __name__ == "__main__":
    main()
