"""Dependency-free session bar chart for the CustomTkinter statistics tab."""
from __future__ import annotations

import math
import tkinter as tk
from datetime import datetime
from typing import Iterable


def session_chart_rows(sessions: Iterable[dict], limit: int = 8) -> list[dict]:
    """Return real, safely normalised session values in chronological order."""
    session_list = list(sessions)
    first_index = max(0, len(session_list) - limit)
    rows: list[dict] = []
    for offset, session in enumerate(session_list[-limit:]):
        try:
            minutes = max(0.0, float(session.get("duration_minutes", 0)))
        except (TypeError, ValueError, AttributeError):
            minutes = 0.0
        raw_started = str(session.get("started_at", ""))
        date_label = ""
        try:
            date_label = datetime.fromisoformat(
                raw_started.replace("Z", "+00:00")
            ).strftime("%m-%d")
        except ValueError:
            pass
        rows.append(
            {
                "number": first_index + offset + 1,
                "minutes": minutes,
                "completed": bool(session.get("completed")),
                "date_label": date_label,
            }
        )
    return rows


class SessionBarChart(tk.Canvas):
    """A small Tk Canvas chart; no matplotlib or other heavy dependency."""

    def __init__(
        self,
        master,
        *,
        background: str = "#ffffff",
        foreground: str = "#303030",
        muted: str = "#777777",
        grid: str = "#e5e5e5",
        completed: str = "#2fa572",
        incomplete: str = "#d68c45",
        **kwargs,
    ):
        super().__init__(
            master,
            bg=background,
            highlightthickness=0,
            borderwidth=0,
            height=250,
            **kwargs,
        )
        self._background = background
        self._foreground = foreground
        self._muted = muted
        self._grid = grid
        self._completed = completed
        self._incomplete = incomplete
        self._rows: list[dict] = []
        self.bind("<Configure>", lambda _event: self.redraw())

    def set_sessions(self, sessions: Iterable[dict]) -> None:
        self._rows = session_chart_rows(sessions)
        self.redraw()

    def redraw(self) -> None:
        self.delete("all")
        width = max(320, self.winfo_width())
        height = max(230, self.winfo_height())
        if not self._rows:
            self.create_text(
                width / 2,
                height / 2 - 12,
                text="暂无专注会话",
                fill=self._foreground,
                font=("Segoe UI", 17, "bold"),
            )
            self.create_text(
                width / 2,
                height / 2 + 24,
                text="完成或停止一次专注后，这里会显示真实会话时长",
                fill=self._muted,
                font=("Segoe UI", 11),
            )
            return

        self.create_text(
            20,
            18,
            anchor="w",
            text=f"最近 {len(self._rows)} 次专注时长（分钟）",
            fill=self._foreground,
            font=("Segoe UI", 13, "bold"),
        )
        self.create_rectangle(
            width - 238, 18, width - 226, 30, fill=self._completed, outline=""
        )
        self.create_text(
            width - 220, 24, anchor="w", text="完成", fill=self._muted, font=("Segoe UI", 10)
        )
        self.create_rectangle(
            width - 154, 18, width - 142, 30, fill=self._incomplete, outline=""
        )
        self.create_text(
            width - 136, 24, anchor="w", text="提前结束", fill=self._muted, font=("Segoe UI", 10)
        )

        left, right, top, bottom = 52, 22, 52, 54
        plot_width = max(1, width - left - right)
        plot_height = max(1, height - top - bottom)
        scale_max = max(1, math.ceil(max(row["minutes"] for row in self._rows)))

        for step in range(5):
            ratio = step / 4
            y = top + plot_height * (1 - ratio)
            value = scale_max * ratio
            self.create_line(left, y, width - right, y, fill=self._grid)
            self.create_text(
                left - 8,
                y,
                anchor="e",
                text=f"{value:g}",
                fill=self._muted,
                font=("Segoe UI", 9),
            )

        slot = plot_width / len(self._rows)
        bar_width = min(62, slot * 0.58)
        for index, row in enumerate(self._rows):
            minutes = row["minutes"]
            bar_height = plot_height * min(minutes, scale_max) / scale_max
            center_x = left + slot * (index + 0.5)
            x0 = center_x - bar_width / 2
            x1 = center_x + bar_width / 2
            y0 = top + plot_height - bar_height
            y1 = top + plot_height
            color = self._completed if row["completed"] else self._incomplete
            if bar_height > 0:
                self.create_rectangle(x0, y0, x1, y1, fill=color, outline="")
            else:
                self.create_line(x0, y1, x1, y1, fill=color, width=2)
            self.create_text(
                center_x,
                max(top + 10, y0 - 10),
                text=f"{minutes:g}",
                fill=self._foreground,
                font=("Segoe UI", 10, "bold"),
            )
            label = f'#{row["number"]}'
            if row["date_label"]:
                label += f'\n{row["date_label"]}'
            self.create_text(
                center_x,
                y1 + 10,
                anchor="n",
                text=label,
                fill=self._muted,
                font=("Segoe UI", 9),
                justify="center",
            )
