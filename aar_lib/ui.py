"""Small status window. While it is open the app runs; closing it stops everything.

Uses tkinter (part of the standard Python install on Windows). The watcher runs in a background thread
and talks to the window through a queue, so the window never freezes during a sync.
"""
from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path

BG, PANEL, LINE, INK, SUB = "#0b0c0f", "#111318", "#23262d", "#eceef2", "#8a8f99"
RED, YELLOW, PURPLE, GREEN = "#e10600", "#f5d000", "#b46bff", "#2ecc71"
MONO = ("Consolas", 10)


class StatusModel:
    """Turns watcher states into what the window shows. No tkinter here, so it is testable."""

    LABELS = {
        "starting": ("Starting", SUB),
        "idle": ("Watching", GREEN),
        "driving": ("On track", YELLOW),
        "waiting": ("Session over", PURPLE),
        "syncing": ("Syncing with Garage 61", PURPLE),
        "ready": ("Report ready", GREEN),
        "error": ("Needs attention", RED),
        "stopped": ("Stopped", SUB),
    }

    def __init__(self):
        self.state, self.info = "starting", {}
        self.last_report: str | None = None
        self.last_sync: datetime | None = None

    def update(self, state: str, info: dict) -> None:
        self.state, self.info = state, info or {}
        if state == "ready" and self.info.get("report"):
            self.last_report = self.info["report"]
        if state == "syncing":
            self.last_sync = datetime.now()

    def headline(self, now: float | None = None) -> tuple[str, str]:
        label, color = self.LABELS.get(self.state, (self.state, SUB))
        if self.state == "waiting" and self.info.get("sync_at"):
            left = max(0, int(self.info["sync_at"] - (now or time.time())))
            more = "Checking again" if self.info.get("retry") else "Syncing"
            return f"{label}. {more} in {left // 60}:{left % 60:02d}", color
        if self.state == "error" and self.info.get("message"):
            return self.info["message"], color
        if self.state == "idle":
            return ("Watching. Drive, then leave the session" if self.info.get("detection", True)
                    else "Watching (timed syncs, iRacing not detected)"), color
        return label, color


class App:
    def __init__(self, *, start_watch, request_sync, stop, run_checks, reports_dir: str, log_file: str,
                 api_status, budget: int):
        import tkinter as tk
        from tkinter import ttk  # noqa: F401  (themes on some systems)
        self.tk = tk
        self.q: queue.Queue = queue.Queue()
        self.model = StatusModel()
        self.request_sync, self.stop, self.run_checks = request_sync, stop, run_checks
        self.reports_dir, self.log_file = reports_dir, log_file
        self.api_status, self.budget = api_status, budget

        r = self.root = tk.Tk()
        r.title("iRacing AAR")
        r.configure(bg=BG)
        r.geometry("520x470")
        r.minsize(460, 420)
        r.protocol("WM_DELETE_WINDOW", self.close)

        stripe = tk.Frame(r, bg=RED, width=6)
        stripe.pack(side="left", fill="y")
        body = tk.Frame(r, bg=BG, padx=16, pady=14)
        body.pack(side="left", fill="both", expand=True)

        tk.Label(body, text=" AFTER ACTION REPORT ", bg=RED, fg="white", font=("Segoe UI", 9, "bold italic")).pack(anchor="w")

        head = tk.Frame(body, bg=BG, pady=10)
        head.pack(fill="x")
        self.dot = tk.Canvas(head, width=14, height=14, bg=BG, highlightthickness=0)
        self.dot.pack(side="left", padx=(0, 8))
        self.dot_id = self.dot.create_oval(2, 2, 12, 12, fill=SUB, outline="")
        self.headline = tk.Label(head, text="Starting", bg=BG, fg=INK, font=("Segoe UI", 13, "bold italic"), anchor="w")
        self.headline.pack(side="left", fill="x")

        grid = tk.Frame(body, bg=PANEL, padx=12, pady=10, highlightbackground=LINE, highlightthickness=1)
        grid.pack(fill="x")
        self.rows = {}
        for i, key in enumerate(("Last sync", "Last report", "API today", "API headroom")):
            tk.Label(grid, text=key.upper(), bg=PANEL, fg=SUB, font=("Segoe UI", 8)).grid(row=i, column=0, sticky="w", pady=2)
            v = tk.Label(grid, text="--", bg=PANEL, fg=INK, font=MONO, anchor="w")
            v.grid(row=i, column=1, sticky="w", padx=(12, 0), pady=2)
            self.rows[key] = v

        btns = tk.Frame(body, bg=BG, pady=10)
        btns.pack(fill="x")
        self.open_btn = self._btn(btns, "Open last report", self.open_last, primary=True)
        self._btn(btns, "Sync now", self.sync_now)
        self._btn(btns, "Reports", lambda: _open_path(self.reports_dir))
        self._btn(btns, "Checks", self.checks)

        tk.Label(body, text="LOG", bg=BG, fg=SUB, font=("Segoe UI", 8)).pack(anchor="w")
        self.log = tk.Text(body, height=9, bg=PANEL, fg="#c9ccd3", font=("Consolas", 9), relief="flat",
                           highlightbackground=LINE, highlightthickness=1, wrap="word")
        self.log.pack(fill="both", expand=True)
        self.log.configure(state="disabled")
        foot = tk.Label(body, text="Closing this window stops the app.", bg=BG, fg=SUB, font=("Segoe UI", 8))
        foot.pack(anchor="w", pady=(6, 0))

        self.worker = threading.Thread(target=start_watch, args=(self.on_log, self.on_state), daemon=True)
        self.worker.start()
        self.root.after(300, self.tick)

    def _btn(self, parent, text, cmd, primary=False):
        b = self.tk.Button(parent, text=text, command=cmd, bg=RED if primary else PANEL, fg="white" if primary else INK,
                           activebackground=RED if primary else LINE, activeforeground="white", relief="flat",
                           font=("Segoe UI", 9, "bold" if primary else "normal"), padx=10, pady=5, bd=0,
                           highlightthickness=0, cursor="hand2")
        b.pack(side="left", padx=(0, 6))
        return b

    # ---------- thread-safe inbound ----------
    def on_log(self, line: str) -> None:
        self.q.put(("log", line))

    def on_state(self, state: str, info: dict) -> None:
        self.q.put(("state", (state, info)))

    # ---------- UI loop ----------
    def tick(self) -> None:
        while True:
            try:
                kind, payload = self.q.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                self._append(payload)
            elif kind == "state":
                self.model.update(*payload)
            elif kind == "checks":
                self._show_checks(payload)
        text, color = self.model.headline()
        self.headline.configure(text=text)
        self.dot.itemconfigure(self.dot_id, fill=color)
        self.rows["Last sync"].configure(text=self.model.last_sync.strftime("%H:%M:%S") if self.model.last_sync else "--")
        self.rows["Last report"].configure(text=Path(self.model.last_report).name[:44] if self.model.last_report else "--")
        used, head = self.api_status()
        self.rows["API today"].configure(text=f"{used} / {self.budget} requests")
        self.rows["API headroom"].configure(
            text=", ".join(f"{k} {v}" for k, v in head.items()) if head else "--  (shown after the first call)")
        if self.model.state == "stopped" and not self.worker.is_alive():
            self.root.destroy()
            return
        self.root.after(500, self.tick)

    def _append(self, line: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", line.rstrip() + "\n")
        self.log.delete("1.0", "end-200l")
        self.log.see("end")
        self.log.configure(state="disabled")

    # ---------- buttons ----------
    def open_last(self) -> None:
        target = self.model.last_report or _newest_report(self.reports_dir)
        if target:
            webbrowser.open(Path(target).resolve().as_uri())
        else:
            self._append("No reports yet.")

    def sync_now(self) -> None:
        self.request_sync()
        self._append("Sync requested.")

    def checks(self) -> None:
        self._append("Running checks...")
        threading.Thread(target=lambda: self.q.put(("checks", self.run_checks())), daemon=True).start()

    def _show_checks(self, results) -> None:
        tk = self.tk
        w = tk.Toplevel(self.root, bg=BG, padx=14, pady=12)
        w.title("Checks")
        colors = {"PASS": GREEN, "WARN": YELLOW, "FAIL": RED}
        for status, name, detail in results:
            row = tk.Frame(w, bg=BG)
            row.pack(fill="x", pady=1)
            tk.Label(row, text=status, width=5, bg=BG, fg=colors.get(status, SUB), font=("Consolas", 9, "bold")).pack(side="left")
            tk.Label(row, text=name, width=22, anchor="w", bg=BG, fg=INK, font=("Segoe UI", 9)).pack(side="left")
            tk.Label(row, text=detail, anchor="w", bg=BG, fg=SUB, font=("Segoe UI", 9), wraplength=360,
                     justify="left").pack(side="left", fill="x")
        self._append("Checks done: " + ", ".join(f"{sum(1 for r in results if r[0] == s)} {s}" for s in ("PASS", "WARN", "FAIL")))

    def close(self) -> None:
        self.headline.configure(text="Stopping...")
        self.stop()
        self.root.after(200, self._wait_close, time.time())

    def _wait_close(self, started: float) -> None:
        if self.worker.is_alive() and time.time() - started < 8:
            self.root.after(200, self._wait_close, started)
        else:
            self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def _newest_report(folder: str) -> str | None:
    files = sorted(Path(folder).glob("*.html"), key=lambda p: p.stat().st_mtime, reverse=True)
    return str(files[0]) if files else None


def _open_path(path: str) -> None:
    Path(path).mkdir(parents=True, exist_ok=True)
    if sys.platform.startswith("win"):
        os.startfile(path)  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])
