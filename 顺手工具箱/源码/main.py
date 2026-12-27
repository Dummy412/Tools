from __future__ import annotations

import csv
import json
import os
import queue
import sys
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Optional

import gateway
import healthcheck
import scheduled
from session_index import SessionIndex, default_sessions_root, fmt_local
from watcher import WatcherService, fmt_age


APP_NAME = "顺手工具箱"
APP_VERSION = "1.1.0"
APP_DIR = Path(
    os.environ.get("SHUNSHOU_DATA_DIR")
    or (Path(os.environ.get("APPDATA", str(Path.home()))) / "ShunshouToolbox")
)
APP_DIR.mkdir(parents=True, exist_ok=True)

BG = "#F5F7F9"
CARD = "#FFFFFF"
TEXT = "#1F2937"
MUTED = "#6B7280"
BORDER = "#E5E7EB"
ACCENT = "#0E7490"
ACCENT_DARK = "#155E75"
HEADER_BG = "#0F3D4A"
OK = "#15803D"
WARN = "#B45309"
ERR = "#B91C1C"
INFO = "#1D4ED8"
GRAY = "#6B7280"

FONT = "Microsoft YaHei UI"


def resource_path(relative: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / relative


def short_cwd(cwd: str) -> str:
    if not cwd:
        return "—"
    path = Path(cwd)
    parts = path.parts
    if len(parts) >= 2:
        return f"{parts[-2]}\\{parts[-1]}"
    return str(path)


def set_text(widget: tk.Text, text: str) -> None:
    widget.configure(state="normal")
    widget.delete("1.0", "end")
    widget.insert("1.0", text)
    widget.configure(state="disabled")


def ui_file() -> Path:
    return APP_DIR / "ui.json"


class WatchDialog(tk.Toplevel):
    def __init__(self, parent, title: str, item: Optional[dict] = None):
        super().__init__(parent)
        self.title(title)
        self.configure(bg=BG)
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()
        self.result: Optional[dict] = None
        self.item = item or {}

        self.name_var = tk.StringVar(value=self.item.get("name", ""))
        self.path_var = tk.StringVar(value=self.item.get("path", ""))
        self.fallback_var = tk.StringVar(value=self.item.get("fallback_path", ""))
        self.process_var = tk.StringVar(value=self.item.get("process", ""))
        self.stale_var = tk.StringVar(value=str(self.item.get("stale_minutes", 30)))
        self.notes_var = tk.StringVar(value=self.item.get("notes", ""))

        outer = tk.Frame(self, bg=BG, padx=16, pady=14)
        outer.pack(fill="both", expand=True)

        def label(row: int, text: str) -> None:
            tk.Label(outer, text=text, bg=BG, fg=TEXT, font=(FONT, 10)).grid(
                row=row, column=0, sticky="w", pady=7
            )

        label(0, "名称")
        ttk.Entry(outer, textvariable=self.name_var, width=46).grid(
            row=0, column=1, columnspan=3, sticky="we", pady=7
        )

        label(1, "文件 / 目录")
        ttk.Entry(outer, textvariable=self.path_var, width=36).grid(
            row=1, column=1, sticky="we", pady=7
        )
        ttk.Button(outer, text="选文件", command=self.pick_file).grid(row=1, column=2, padx=4)
        ttk.Button(outer, text="选目录", command=self.pick_folder).grid(row=1, column=3)

        label(2, "进程名（可选）")
        ttk.Entry(outer, textvariable=self.process_var, width=20).grid(
            row=2, column=1, sticky="w", pady=7
        )
        tk.Label(
            outer,
            text="例如 python.exe / node.exe；只盯日志可不填",
            bg=BG,
            fg=MUTED,
            font=(FONT, 9),
        ).grid(row=2, column=2, columnspan=2, sticky="w")

        label(3, "停滞阈值")
        stale_frame = tk.Frame(outer, bg=BG)
        stale_frame.grid(row=3, column=1, sticky="w", pady=7)
        ttk.Spinbox(stale_frame, from_=1, to=10080, textvariable=self.stale_var, width=8).pack(side="left")
        tk.Label(stale_frame, text="分钟没有更新就提醒", bg=BG, fg=MUTED, font=(FONT, 9)).pack(
            side="left", padx=6
        )

        label(4, "兜底文件（可选）")
        fallback_row = tk.Frame(outer, bg=BG)
        fallback_row.grid(row=4, column=1, columnspan=3, sticky="we", pady=7)
        ttk.Entry(fallback_row, textvariable=self.fallback_var, width=36).pack(side="left", fill="x", expand=True)
        ttk.Button(fallback_row, text="选文件", command=self.pick_fallback).pack(side="left", padx=4)

        label(5, "备注")
        ttk.Entry(outer, textvariable=self.notes_var, width=46).grid(
            row=5, column=1, columnspan=3, sticky="we", pady=7
        )

        buttons = tk.Frame(outer, bg=BG)
        buttons.grid(row=6, column=0, columnspan=4, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text="取消", command=self.destroy).pack(side="right", padx=6)
        ttk.Button(buttons, text="保存", style="Accent.TButton", command=self.save).pack(side="right")

        self.update_idletasks()
        self.center_on(parent)

    def center_on(self, parent) -> None:
        parent.update_idletasks()
        x = parent.winfo_rootx() + max(0, (parent.winfo_width() - self.winfo_width()) // 2)
        y = parent.winfo_rooty() + max(0, (parent.winfo_height() - self.winfo_height()) // 3)
        self.geometry(f"+{x}+{y}")

    def pick_file(self) -> None:
        path = filedialog.askopenfilename(parent=self, title="选择要监控的文件")
        if path:
            self.path_var.set(path)
            if not self.name_var.get().strip():
                self.name_var.set(Path(path).stem)

    def pick_folder(self) -> None:
        path = filedialog.askdirectory(parent=self, title="选择要监控的目录")
        if path:
            self.path_var.set(path)
            if not self.name_var.get().strip():
                self.name_var.set(Path(path).name)

    def pick_fallback(self) -> None:
        path = filedialog.askopenfilename(parent=self, title="选择兜底文件")
        if path:
            self.fallback_var.set(path)

    def save(self) -> None:
        name = self.name_var.get().strip()
        path = self.path_var.get().strip()
        process = self.process_var.get().strip()
        if not name:
            messagebox.showwarning("缺少名称", "给这个看守起个名字吧。", parent=self)
            return
        if not path and not process:
            messagebox.showwarning("缺少目标", "至少选择文件/目录，或填写进程名。", parent=self)
            return
        try:
            stale = int(self.stale_var.get())
        except ValueError:
            messagebox.showwarning("阈值错误", "停滞阈值必须是整数分钟。", parent=self)
            return
        self.result = {
            "name": name,
            "path": path,
            "fallback_path": self.fallback_var.get().strip(),
            "process": process,
            "stale_minutes": max(1, stale),
            "notes": self.notes_var.get().strip(),
            "enabled": True,
        }
        self.destroy()


class BaseTab(ttk.Frame):
    def __init__(self, parent, app: "ToolboxApp"):
        super().__init__(parent, style="TFrame", padding=14)
        self.app = app

    def on_show(self) -> None:
        pass


class SessionTab(BaseTab):
    def __init__(self, parent, app: "ToolboxApp"):
        super().__init__(parent, app)
        self.index = app.session_index
        self.rows: list[dict] = []
        self.mode = "browse"
        self.current_thread_id: Optional[int] = None
        self.progress_queue: queue.Queue = queue.Queue()
        self.indexing = False

        self.keyword_var = tk.StringVar()
        self.scope_var = tk.StringVar(value="全部")
        self.days_var = tk.StringVar(value="全部时间")
        self.stats_var = tk.StringVar(value="索引准备中…")

        self.build()
        self.after(250, self.start_index_update)

    def build(self) -> None:
        toolbar = tk.Frame(self, bg=BG)
        toolbar.pack(fill="x", pady=(0, 8))

        tk.Label(toolbar, text="关键词", bg=BG, fg=TEXT, font=(FONT, 10)).pack(side="left")
        self.search_entry = ttk.Entry(toolbar, textvariable=self.keyword_var, width=38)
        self.search_entry.pack(side="left", padx=(8, 6))
        self.search_entry.bind("<Return>", lambda _event: self.do_search())

        ttk.Button(toolbar, text="搜索", style="Accent.TButton", command=self.do_search).pack(side="left")
        ttk.Button(toolbar, text="清除", command=self.clear_search).pack(side="left", padx=6)

        ttk.Combobox(
            toolbar,
            textvariable=self.scope_var,
            values=["全部", "我的提问", "助手回复"],
            width=9,
            state="readonly",
        ).pack(side="left", padx=(8, 4))
        ttk.Combobox(
            toolbar,
            textvariable=self.days_var,
            values=["全部时间", "今天", "近7天", "近30天"],
            width=9,
            state="readonly",
        ).pack(side="left", padx=4)

        ttk.Button(toolbar, text="重建索引", command=self.confirm_rebuild).pack(side="right")
        tk.Label(toolbar, textvariable=self.stats_var, bg=BG, fg=MUTED, font=(FONT, 9)).pack(
            side="right", padx=10
        )

        actions = tk.Frame(self, bg=BG)
        actions.pack(fill="x", pady=(0, 8))
        ttk.Button(actions, text="今日小结", command=self.export_digest).pack(side="left")
        ttk.Button(actions, text="导出当前结果", command=self.export_results).pack(side="left", padx=6)
        ttk.Button(actions, text="复制详情", command=self.copy_detail).pack(side="left")
        ttk.Button(actions, text="打开会话目录", command=self.open_session_folder).pack(side="left", padx=6)

        paned = ttk.Panedwindow(self, orient="horizontal")
        paned.pack(fill="both", expand=True)

        left = tk.Frame(paned, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        right = tk.Frame(paned, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        paned.add(left, weight=3)
        paned.add(right, weight=2)

        columns = ("time", "role", "project", "snippet")
        self.tree = ttk.Treeview(left, columns=columns, show="headings", selectmode="browse")
        self.tree.heading("time", text="时间")
        self.tree.heading("role", text="角色")
        self.tree.heading("project", text="项目")
        self.tree.heading("snippet", text="摘要")
        self.tree.column("time", width=132, anchor="w", stretch=False)
        self.tree.column("role", width=52, anchor="center", stretch=False)
        self.tree.column("project", width=160, anchor="w", stretch=False)
        self.tree.column("snippet", width=340, anchor="w")
        tree_scroll = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        tree_scroll_x = ttk.Scrollbar(left, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=tree_scroll.set, xscrollcommand=tree_scroll_x.set)
        self.tree.pack(side="left", fill="both", expand=True)
        tree_scroll.pack(side="right", fill="y")
        tree_scroll_x.pack(side="bottom", fill="x")
        self.tree.bind("<<TreeviewSelect>>", self.on_select)
        self.after(400, lambda: paned.sashpos(0, 690))

        detail_header = tk.Frame(right, bg=CARD)
        detail_header.pack(fill="x", padx=10, pady=(8, 2))
        tk.Label(detail_header, text="详情", bg=CARD, fg=TEXT, font=(FONT, 10, "bold")).pack(side="left")
        self.detail_hint = tk.Label(detail_header, text="", bg=CARD, fg=MUTED, font=(FONT, 9))
        self.detail_hint.pack(side="right")

        self.detail = tk.Text(
            right,
            wrap="word",
            bg="#FBFCFD",
            fg=TEXT,
            relief="flat",
            font=(FONT, 10),
            padx=12,
            pady=10,
            state="disabled",
            cursor="arrow",
        )
        detail_scroll = ttk.Scrollbar(right, orient="vertical", command=self.detail.yview)
        self.detail.configure(yscrollcommand=detail_scroll.set)
        self.detail.pack(side="left", fill="both", expand=True, padx=(6, 0), pady=(0, 8))
        detail_scroll.pack(side="right", fill="y", pady=(0, 8), padx=(0, 4))

        self.detail.tag_configure("header", font=(FONT, 12, "bold"), foreground=TEXT, spacing3=4)
        self.detail.tag_configure("meta", font=(FONT, 9), foreground=MUTED, spacing3=8)
        self.detail.tag_configure("speaker", font=(FONT, 10, "bold"), foreground=ACCENT_DARK, spacing1=8)
        self.detail.tag_configure("body", font=(FONT, 10), foreground=TEXT, spacing3=2)
        self.detail.tag_configure("hit", background="#FEF3C7", foreground="#7C2D12")

    def start_index_update(self) -> None:
        if self.indexing:
            return
        self.indexing = True
        self.app.set_status("正在更新本地索引…")

        def progress(done: int, total: int, name: str) -> None:
            self.progress_queue.put(("progress", done, total, name))

        def worker() -> None:
            try:
                updated, total = self.index.update_incremental(progress=progress)
                self.progress_queue.put(("done", updated, total, ""))
            except Exception as exc:  # noqa: BLE001
                self.progress_queue.put(("error", 0, 0, str(exc)))

        threading.Thread(target=worker, daemon=True).start()
        self.after(120, self.poll_progress)

    def poll_progress(self) -> None:
        try:
            while True:
                kind, done, total, extra = self.progress_queue.get_nowait()
                if kind == "progress":
                    self.app.set_status(f"正在更新索引 {done}/{total} · {extra}")
                elif kind == "done":
                    self.indexing = False
                    self.refresh_stats()
                    if self.keyword_var.get().strip():
                        self.do_search()
                    else:
                        self.show_recent()
                    self.app.set_status(f"索引已就绪 · 本次更新 {done}/{total} 个文件")
                    return
                elif kind == "error":
                    self.indexing = False
                    self.refresh_stats()
                    self.app.set_status("索引更新失败")
                    messagebox.showerror("索引失败", str(extra), parent=self)
                    return
        except queue.Empty:
            pass
        self.after(200, self.poll_progress)

    def confirm_rebuild(self) -> None:
        if self.indexing:
            messagebox.showinfo("请稍等", "索引正在更新中。", parent=self)
            return
        if not messagebox.askyesno(
            "重建索引",
            "会重新读取全部 Codex 会话文件（只读，不会修改聊天记录）。继续吗？",
            parent=self,
        ):
            return
        self.indexing = True
        self.app.set_status("正在重建索引…")

        def progress(done: int, total: int, name: str) -> None:
            self.progress_queue.put(("progress", done, total, name))

        def worker() -> None:
            try:
                updated, total = self.index.rebuild(progress=progress)
                self.progress_queue.put(("done", updated, total, ""))
            except Exception as exc:  # noqa: BLE001
                self.progress_queue.put(("error", 0, 0, str(exc)))

        threading.Thread(target=worker, daemon=True).start()
        self.after(120, self.poll_progress)

    def refresh_stats(self) -> None:
        stats = self.index.stats()
        last = fmt_local(stats.last_update, "%m-%d %H:%M") if stats.last_update else "—"
        self.stats_var.set(f"{stats.threads} 话题 / {stats.user_messages} 提问 · 最近 {last}")

    def _clear_tree(self) -> None:
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.rows = []

    def show_recent(self) -> None:
        self.mode = "browse"
        self._clear_tree()
        for thread in self.index.recent_threads(120):
            row = {
                "kind": "thread",
                "thread_id": thread["id"],
                "time": fmt_local(thread["ended_at"]),
                "role": "",
                "project": short_cwd(thread["cwd"]),
                "snippet": thread["title"],
            }
            self.rows.append(row)
            self.tree.insert(
                "",
                "end",
                values=(row["time"], "", row["project"], row["snippet"]),
            )
        self.detail_hint.configure(text="最近话题")
        if self.rows:
            self.tree.selection_set(self.tree.get_children()[0])

    def do_search(self) -> None:
        keyword = self.keyword_var.get().strip()
        if not keyword:
            self.show_recent()
            return
        scope_map = {"全部": "all", "我的提问": "user", "助手回复": "assistant"}
        days_map = {"全部时间": None, "今天": 1, "近7天": 7, "近30天": 30}
        self.mode = "search"
        self._clear_tree()
        results = self.index.search(
            keyword,
            scope=scope_map.get(self.scope_var.get(), "all"),
            days=days_map.get(self.days_var.get()),
        )
        for result in results:
            role = "我" if result["role"] == "user" else "助手"
            row = {
                "kind": "message",
                "thread_id": result["thread_id"],
                "message_id": result["id"],
                "time": fmt_local(result["ts"]),
                "role": role,
                "project": short_cwd(result["cwd"]),
                "snippet": result["snippet"],
            }
            self.rows.append(row)
            self.tree.insert(
                "",
                "end",
                values=(row["time"], role, row["project"], row["snippet"]),
            )
        self.detail_hint.configure(text=f"{len(results)} 条命中")
        self.app.set_status(f"搜索“{keyword}” · {len(results)} 条结果")
        if self.rows:
            self.tree.selection_set(self.tree.get_children()[0])
        else:
            set_text(self.detail, "没有找到匹配内容。\n\n换个短一点的关键词试试，比如只搜一个词。")

    def clear_search(self) -> None:
        self.keyword_var.set("")
        self.scope_var.set("全部")
        self.days_var.set("全部时间")
        self.show_recent()
        self.app.set_status("已回到最近话题")

    def on_select(self, _event=None) -> None:
        selection = self.tree.selection()
        if not selection:
            return
        index = self.tree.index(selection[0])
        if index < 0 or index >= len(self.rows):
            return
        row = self.rows[index]
        self.current_thread_id = row["thread_id"]
        self.render_thread(row["thread_id"], row.get("message_id"))

    def render_thread(self, thread_id: int, hit_message_id: Optional[int] = None) -> None:
        detail = self.index.thread_detail(thread_id)
        if not detail:
            return
        thread = detail["thread"]
        messages = detail["messages"]
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        self.detail.insert("end", thread["title"] + "\n", "header")
        meta = (
            f"{fmt_local(thread['started_at'])} → {fmt_local(thread['ended_at'])}"
            f" · {thread['user_count']} 提问 / {thread['assistant_count']} 回复\n"
            f"{thread['cwd']}"
        )
        self.detail.insert("end", meta + "\n\n", "meta")

        if hit_message_id is not None:
            hit = next((m for m in messages if m.get("id") == hit_message_id), None)
            if hit:
                self.detail.insert("end", "命中内容\n", "speaker")
                self.detail.insert("end", hit["text"][:2000] + "\n\n", "hit")

        for message in messages:
            if message["role"] == "assistant" and message.get("phase") == "commentary":
                continue
            speaker = "我" if message["role"] == "user" else "助手"
            stamp = fmt_local(message["ts"], "%m-%d %H:%M")
            self.detail.insert("end", f"[{stamp}] {speaker}\n", "speaker")
            self.detail.insert("end", message["text"] + "\n\n", "body")
        self.detail.configure(state="disabled")
        self.detail.yview_moveto(0)

    def copy_detail(self) -> None:
        text = self.detail.get("1.0", "end-1c")
        if not text.strip():
            return
        self.clipboard_clear()
        self.clipboard_append(text)
        self.app.set_status("详情已复制到剪贴板")

    def open_session_folder(self) -> None:
        if not self.current_thread_id:
            return
        detail = self.index.thread_detail(self.current_thread_id)
        file_path = detail.get("thread", {}).get("file_path")
        if file_path and Path(file_path).exists():
            os.startfile(str(Path(file_path).parent))

    def export_results(self) -> None:
        if not self.rows:
            messagebox.showinfo("没有结果", "先搜索或选择一个话题。", parent=self)
            return
        path = filedialog.asksaveasfilename(
            parent=self,
            title="导出搜索结果",
            defaultextension=".csv",
            filetypes=[("CSV 表格", "*.csv"), ("Markdown", "*.md")],
            initialfile=f"Codex检索-{datetime.now():%Y%m%d-%H%M}.csv",
        )
        if not path:
            return
        if path.lower().endswith(".md"):
            lines = ["# Codex 检索结果", ""]
            for row in self.rows:
                lines.append(f"- {row['time']} · {row['project']} · {row['snippet']}")
            Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
        else:
            with open(path, "w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["时间", "角色", "项目", "摘要"])
                for row in self.rows:
                    writer.writerow([row["time"], row["role"], row["project"], row["snippet"]])
        self.app.set_status(f"已导出：{path}")

    def export_digest(self) -> None:
        digest = self.index.daily_digest()
        text = self.index.export_markdown_digest(digest)
        path = filedialog.asksaveasfilename(
            parent=self,
            title="保存今日小结",
            defaultextension=".md",
            filetypes=[("Markdown", "*.md")],
            initialfile=f"Codex今日小结-{digest['date']}.md",
        )
        if not path:
            return
        Path(path).write_text(text, encoding="utf-8-sig")
        self.app.set_status(f"今日小结已保存：{path}（{len(digest['threads'])} 个话题）")


class WatcherTab(BaseTab):
    def __init__(self, parent, app: "ToolboxApp"):
        super().__init__(parent, app)
        self.service = app.watcher_service
        self.rows: list[dict] = []
        self.previous_status: dict[str, str] = {}
        self.first_check = True
        self.build()
        self.after(400, self.refresh_all)
        self.after(20_000, self.auto_refresh)

    def build(self) -> None:
        toolbar = tk.Frame(self, bg=BG)
        toolbar.pack(fill="x", pady=(0, 8))
        ttk.Button(toolbar, text="添加看守", style="Accent.TButton", command=self.add_item).pack(side="left")
        ttk.Button(toolbar, text="编辑", command=self.edit_item).pack(side="left", padx=6)
        ttk.Button(toolbar, text="删除", command=self.delete_item).pack(side="left")
        ttk.Button(toolbar, text="立即检查", command=self.refresh_all).pack(side="left", padx=6)
        self.summary_var = tk.StringVar(value="等待检查…")
        tk.Label(toolbar, textvariable=self.summary_var, bg=BG, fg=MUTED, font=(FONT, 9)).pack(
            side="right"
        )

        tree_frame = tk.Frame(self, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        tree_frame.pack(fill="both", expand=True)
        columns = ("status", "name", "target", "activity", "detail")
        self.tree = ttk.Treeview(tree_frame, columns=columns, show="headings", selectmode="browse")
        self.tree.heading("status", text="状态")
        self.tree.heading("name", text="名称")
        self.tree.heading("target", text="监控对象")
        self.tree.heading("activity", text="最近活动")
        self.tree.heading("detail", text="说明")
        self.tree.column("status", width=90, anchor="center", stretch=False)
        self.tree.column("name", width=150, anchor="w", stretch=False)
        self.tree.column("target", width=330, anchor="w")
        self.tree.column("activity", width=110, anchor="w", stretch=False)
        self.tree.column("detail", width=260, anchor="w")
        scroll = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self.on_select)
        self.tree.tag_configure("ok", foreground=OK)
        self.tree.tag_configure("running", foreground=INFO)
        self.tree.tag_configure("stale", foreground=WARN)
        self.tree.tag_configure("fallback", foreground=WARN)
        self.tree.tag_configure("ended", foreground=GRAY)
        self.tree.tag_configure("error", foreground=ERR)

        detail_frame = tk.Frame(self, bg=BG)
        detail_frame.pack(fill="both", expand=True, pady=(10, 0))
        tk.Label(detail_frame, text="最近输出 / 目录内容", bg=BG, fg=TEXT, font=(FONT, 10, "bold")).pack(
            anchor="w", pady=(0, 4)
        )
        text_card = tk.Frame(detail_frame, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        text_card.pack(fill="both", expand=True)
        self.tail_text = tk.Text(
            text_card,
            height=9,
            wrap="none",
            bg="#101827",
            fg="#D1FAE5",
            relief="flat",
            font=("Consolas", 9),
            padx=10,
            pady=8,
            state="disabled",
        )
        tail_scroll_y = ttk.Scrollbar(text_card, orient="vertical", command=self.tail_text.yview)
        tail_scroll_x = ttk.Scrollbar(text_card, orient="horizontal", command=self.tail_text.xview)
        self.tail_text.configure(yscrollcommand=tail_scroll_y.set, xscrollcommand=tail_scroll_x.set)
        self.tail_text.pack(side="left", fill="both", expand=True)
        tail_scroll_y.pack(side="right", fill="y")
        tail_scroll_x.pack(side="bottom", fill="x")

    def auto_refresh(self) -> None:
        self.refresh_all(silent=True)
        self.after(20_000, self.auto_refresh)

    def refresh_all(self, silent: bool = False) -> None:
        self._clear_tree()
        alert = None
        for idx, item in enumerate(self.service.items):
            if not item.get("enabled", True):
                status = {"status": "ended", "label": "已停用", "detail": "", "age_text": "—"}
            else:
                status = self.service.check(item)
            row = {"index": idx, "item": item, "status": status}
            self.rows.append(row)
            target = item.get("path") or f"进程：{item.get('process')}"
            self.tree.insert(
                "",
                "end",
                values=(status["label"], item["name"], target, status["age_text"], status.get("detail", "")),
                tags=(status["status"],),
            )
            old = self.previous_status.get(item["id"])
            if not self.first_check and old and old != status["status"] and status["status"] in (
                "stale",
                "fallback",
                "ended",
                "error",
            ):
                alert = f"{item['name']}：{status['label']}"
            self.previous_status[item["id"]] = status["status"]
        self.first_check = False
        self.summary_var.set(
            f"{len(self.rows)} 个看守 · 最后检查 {datetime.now():%H:%M:%S}"
        )
        if alert:
            self.bell()
            self.app.flash_window()
            self.app.set_status("提醒：" + alert)
        elif not silent:
            self.app.set_status("看守状态已刷新")
        if self.rows and not self.tree.selection():
            self.tree.selection_set(self.tree.get_children()[0])
            self.on_select()

    def _clear_tree(self) -> None:
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.rows = []

    def selected_row(self) -> Optional[dict]:
        selection = self.tree.selection()
        if not selection:
            return None
        index = self.tree.index(selection[0])
        if 0 <= index < len(self.rows):
            return self.rows[index]
        return None

    def on_select(self, _event=None) -> None:
        row = self.selected_row()
        if not row:
            return
        item = row["item"]
        path_text = item.get("path", "")
        if path_text:
            tail = self.service.tail(Path(path_text), lines=40)
        else:
            tail = f"进程看守：{item.get('process')}\n（没有绑定日志文件）"
        set_text(self.tail_text, tail)

    def add_item(self) -> None:
        dialog = WatchDialog(self, "添加看守")
        self.wait_window(dialog)
        if dialog.result:
            self.service.add(dialog.result)
            self.refresh_all()
            self.app.set_status(f"已添加看守：{dialog.result['name']}")

    def edit_item(self) -> None:
        row = self.selected_row()
        if not row:
            return
        dialog = WatchDialog(self, "编辑看守", row["item"])
        self.wait_window(dialog)
        if dialog.result:
            self.service.update(row["index"], dialog.result)
            self.refresh_all()
            self.app.set_status("看守已更新")

    def delete_item(self) -> None:
        row = self.selected_row()
        if not row:
            return
        if messagebox.askyesno("删除看守", f"删除“{row['item']['name']}”？", parent=self):
            self.service.remove(row["index"])
            self.refresh_all()
            self.app.set_status("看守已删除")


class TasksTab(BaseTab):
    def __init__(self, parent, app: "ToolboxApp"):
        super().__init__(parent, app)
        self.tasks: list[dict] = []
        self.filtered: list[dict] = []
        self.loading = False
        self.loaded_once = False
        self.search_var = tk.StringVar()
        self.non_ms_var = tk.BooleanVar(value=True)
        self.summary_var = tk.StringVar(value="尚未加载")
        self.build()

    def build(self) -> None:
        toolbar = tk.Frame(self, bg=BG)
        toolbar.pack(fill="x", pady=(0, 8))
        ttk.Button(toolbar, text="刷新", style="Accent.TButton", command=self.refresh).pack(side="left")
        ttk.Button(toolbar, text="立即运行", command=self.run_selected).pack(side="left", padx=6)
        ttk.Button(toolbar, text="启用 / 禁用", command=self.toggle_selected).pack(side="left")
        ttk.Button(toolbar, text="打开任务计划程序", command=self.open_scheduler).pack(side="left", padx=6)
        tk.Label(toolbar, text="筛选", bg=BG, fg=TEXT, font=(FONT, 10)).pack(side="left", padx=(12, 4))
        search = ttk.Entry(toolbar, textvariable=self.search_var, width=22)
        search.pack(side="left")
        search.bind("<KeyRelease>", lambda _event: self.apply_filter())
        ttk.Checkbutton(
            toolbar,
            text="只看非微软任务",
            variable=self.non_ms_var,
            command=self.apply_filter,
        ).pack(side="left", padx=8)
        tk.Label(toolbar, textvariable=self.summary_var, bg=BG, fg=MUTED, font=(FONT, 9)).pack(
            side="right"
        )

        tree_frame = tk.Frame(self, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        tree_frame.pack(fill="both", expand=True)
        columns = ("name", "state", "last", "result", "next", "path")
        self.tree = ttk.Treeview(tree_frame, columns=columns, show="headings", selectmode="browse")
        headings = {
            "name": "任务名",
            "state": "状态",
            "last": "上次运行",
            "result": "结果",
            "next": "下次运行",
            "path": "路径",
        }
        widths = {"name": 250, "state": 70, "last": 140, "result": 90, "next": 140, "path": 180}
        for key in columns:
            self.tree.heading(key, text=headings[key])
            self.tree.column(key, width=widths[key], anchor="w", stretch=(key == "name"))
        scroll = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self.on_select)
        self.tree.tag_configure("ok", foreground=TEXT)
        self.tree.tag_configure("bad", foreground=ERR)
        self.tree.tag_configure("disabled", foreground=GRAY)
        self.tree.tag_configure("running", foreground=INFO)

        detail_frame = tk.Frame(self, bg=BG)
        detail_frame.pack(fill="both", expand=True, pady=(10, 0))
        tk.Label(detail_frame, text="任务详情", bg=BG, fg=TEXT, font=(FONT, 10, "bold")).pack(
            anchor="w", pady=(0, 4)
        )
        text_card = tk.Frame(detail_frame, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        text_card.pack(fill="both", expand=True)
        self.detail = tk.Text(
            text_card,
            height=6,
            wrap="word",
            bg="#FBFCFD",
            fg=TEXT,
            relief="flat",
            font=(FONT, 10),
            padx=10,
            pady=8,
            state="disabled",
        )
        self.detail.pack(fill="both", expand=True)

    def on_show(self) -> None:
        if not self.loaded_once:
            self.refresh()

    def refresh(self) -> None:
        if self.loading:
            return
        self.loading = True
        self.summary_var.set("正在读取任务…")
        self.app.set_status("正在读取 Windows 定时任务…")

        def worker() -> None:
            try:
                tasks = scheduled.list_tasks()
                self.after(0, lambda: self.on_loaded(tasks, None))
            except Exception as exc:  # noqa: BLE001
                error_text = str(exc)
                self.after(0, lambda: self.on_loaded([], error_text))

        threading.Thread(target=worker, daemon=True).start()

    def on_loaded(self, tasks: list[dict], error: Optional[str]) -> None:
        self.loading = False
        self.loaded_once = True
        if error:
            self.summary_var.set("读取失败")
            messagebox.showerror("读取定时任务失败", error, parent=self)
            return
        self.tasks = tasks
        self.apply_filter()
        self.app.set_status(f"定时任务已加载 · {len(tasks)} 个")

    def apply_filter(self) -> None:
        keyword = self.search_var.get().strip().lower()
        filtered = []
        for task in self.tasks:
            if self.non_ms_var.get() and task["path"].lower().startswith("\\microsoft"):
                continue
            if keyword and keyword not in task["name"].lower() and keyword not in task["path"].lower():
                continue
            filtered.append(task)
        self.filtered = filtered
        for item in self.tree.get_children():
            self.tree.delete(item)
        for task in filtered:
            result = scheduled.result_text(task["last_result"])
            tag = "ok"
            if scheduled.is_disabled(task["state"]):
                tag = "disabled"
            elif scheduled.is_running(task["state"]):
                tag = "running"
            elif not scheduled.result_ok(task["last_result"]):
                tag = "bad"
            self.tree.insert(
                "",
                "end",
                values=(
                    task["name"],
                    scheduled.state_text(task["state"]),
                    task["last_run"] or "—",
                    result,
                    task["next_run"] or "—",
                    task["path"],
                ),
                tags=(tag,),
            )
        self.summary_var.set(f"共 {len(self.tasks)} · 显示 {len(filtered)}")
        if filtered and not self.tree.selection():
            self.tree.selection_set(self.tree.get_children()[0])
            self.on_select()

    def selected_task(self) -> Optional[dict]:
        selection = self.tree.selection()
        if not selection:
            return None
        index = self.tree.index(selection[0])
        if 0 <= index < len(self.filtered):
            return self.filtered[index]
        return None

    def on_select(self, _event=None) -> None:
        task = self.selected_task()
        if not task:
            return
        text = (
            f"任务：{task['name']}\n"
            f"路径：{task['path']}\n"
            f"状态：{scheduled.state_text(task['state'])}    上次结果：{scheduled.result_text(task['last_result'])}"
            f"（{task['last_result']}）\n"
            f"作者：{task['author'] or '—'}\n"
            f"动作：{task['action'] or '—'}"
        )
        set_text(self.detail, text)

    def run_selected(self) -> None:
        task = self.selected_task()
        if not task:
            return
        if not messagebox.askyesno("立即运行", f"现在运行“{task['name']}”？", parent=self):
            return
        ok, message = scheduled.run_task(task)
        if ok:
            self.app.set_status(f"已触发：{task['name']}")
            self.after(1200, self.refresh)
        else:
            messagebox.showerror("运行失败", message, parent=self)

    def toggle_selected(self) -> None:
        task = self.selected_task()
        if not task:
            return
        enable = scheduled.is_disabled(task["state"])
        action = "启用" if enable else "禁用"
        if not messagebox.askyesno(action, f"{action}“{task['name']}”？", parent=self):
            return
        ok, message = scheduled.set_enabled(task, enable)
        if ok:
            self.app.set_status(f"已{action}：{task['name']}")
            self.after(800, self.refresh)
        else:
            messagebox.showerror(f"{action}失败", message, parent=self)

    def open_scheduler(self) -> None:
        error = scheduled.open_task_scheduler()
        if error:
            messagebox.showerror("打开失败", error, parent=self)


class GatewayTab(BaseTab):
    def __init__(self, parent, app: "ToolboxApp"):
        super().__init__(parent, app)
        self.loaded_once = False
        self.checking = False
        self.report: Optional[dict] = None
        self.build()

    def build(self) -> None:
        toolbar = tk.Frame(self, bg=BG)
        toolbar.pack(fill="x", pady=(0, 10))
        ttk.Button(toolbar, text="一键体检", style="Accent.TButton", command=self.run_check).pack(side="left")
        ttk.Button(toolbar, text="复制报告", command=self.copy_report).pack(side="left", padx=6)
        ttk.Button(toolbar, text="打开 magpie 配置目录", command=self.open_config_dir).pack(side="left")
        self.summary_var = tk.StringVar(value="尚未体检")
        tk.Label(toolbar, textvariable=self.summary_var, bg=BG, fg=MUTED, font=(FONT, 9)).pack(side="right")

        cards = tk.Frame(self, bg=BG)
        cards.pack(fill="x", pady=(0, 10))
        self.card_gateway = self.make_card(cards, "magpie 网关", "127.0.0.1:3425", "等待检查")
        self.card_proxy = self.make_card(cards, "自愈代理", "127.0.0.1:3499", "等待检查")
        self.card_compare = self.make_card(cards, "目录对比", "3425 vs 3499", "等待检查")
        self.card_gateway.pack(side="left", fill="both", expand=True, padx=(0, 8))
        self.card_proxy.pack(side="left", fill="both", expand=True, padx=8)
        self.card_compare.pack(side="left", fill="both", expand=True, padx=(8, 0))

        text_card = tk.Frame(self, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        text_card.pack(fill="both", expand=True)
        self.report_text = tk.Text(
            text_card,
            wrap="word",
            bg="#FBFCFD",
            fg=TEXT,
            relief="flat",
            font=(FONT, 10),
            padx=12,
            pady=10,
            state="disabled",
        )
        self.report_text.pack(fill="both", expand=True)

    def make_card(self, parent, title: str, subtitle: str, initial: str) -> tk.Frame:
        card = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=12)
        tk.Label(card, text=title, bg=CARD, fg=MUTED, font=(FONT, 9)).pack(anchor="w")
        status = tk.Label(card, text=initial, bg=CARD, fg=TEXT, font=(FONT, 16, "bold"))
        status.pack(anchor="w", pady=(2, 0))
        detail = tk.Label(card, text=subtitle, bg=CARD, fg=MUTED, font=(FONT, 9))
        detail.pack(anchor="w")
        card.status_label = status  # type: ignore[attr-defined]
        card.detail_label = detail  # type: ignore[attr-defined]
        return card

    def on_show(self) -> None:
        if not self.loaded_once:
            self.run_check()

    def run_check(self) -> None:
        if self.checking:
            return
        self.checking = True
        self.summary_var.set("检查中…")
        self.card_gateway.status_label.configure(text="检查中", fg=TEXT)
        self.card_proxy.status_label.configure(text="检查中", fg=TEXT)
        self.card_compare.status_label.configure(text="检查中", fg=TEXT)

        def worker() -> None:
            try:
                report = gateway.check_all()
                self.after(0, lambda: self.on_result(report))
            except Exception as exc:  # noqa: BLE001
                error_text = str(exc)
                self.after(0, lambda: self.on_error(error_text))

        threading.Thread(target=worker, daemon=True).start()

    def on_result(self, report: dict) -> None:
        self.checking = False
        self.loaded_once = True
        self.report = report
        self.render_cards(report)
        set_text(self.report_text, gateway.report_text(report))
        self.summary_var.set(f"上次体检 {datetime.now():%H:%M:%S}")
        self.app.set_status("网关体检完成")

    def on_error(self, error: str) -> None:
        self.checking = False
        self.loaded_once = True
        self.summary_var.set("体检失败")
        set_text(self.report_text, error)
        messagebox.showerror("体检失败", error, parent=self)

    def render_cards(self, report: dict) -> None:
        for key, card in (("gateway", self.card_gateway), ("proxy", self.card_proxy)):
            item = report[key]
            if item["ok"]:
                card.status_label.configure(text="正常", fg=OK)
                card.detail_label.configure(
                    text=f"{item['latency_ms']} ms · {item['model_count']} 个模型"
                )
            else:
                card.status_label.configure(text="异常", fg=ERR)
                card.detail_label.configure(text=item["error"][:60] or "无法连接")
        comparison = report["comparison"]
        missing = len(comparison["missing_in_proxy"])
        extra = len(comparison["extra_in_proxy"])
        if missing == 0 and extra == 0:
            self.card_compare.status_label.configure(text="一致", fg=OK)
            self.card_compare.detail_label.configure(text="两层模型目录完全相同")
        else:
            self.card_compare.status_label.configure(text="不一致", fg=WARN)
            self.card_compare.detail_label.configure(text=f"代理缺少 {missing} · 多出 {extra}")

    def copy_report(self) -> None:
        if not self.report:
            return
        text = gateway.report_text(self.report)
        self.clipboard_clear()
        self.clipboard_append(text)
        self.app.set_status("体检报告已复制")

    def open_config_dir(self) -> None:
        folder = gateway.magpie_config_dir()
        if folder.exists():
            os.startfile(str(folder))
        else:
            messagebox.showinfo("目录不存在", str(folder), parent=self)


class HealthTab(BaseTab):
    def __init__(self, parent, app: "ToolboxApp"):
        super().__init__(parent, app)
        self.report: Optional[dict] = None
        self.checking = False
        self.summary_var = tk.StringVar(value="点击「开始体检」生成本周卡片")
        self.score_var = tk.StringVar(value="—")
        self.score_level_var = tk.StringVar(value="尚未检查")
        self.build()

    def build(self) -> None:
        toolbar = tk.Frame(self, bg=BG)
        toolbar.pack(fill="x", pady=(0, 8))
        ttk.Button(toolbar, text="开始体检", style="Accent.TButton", command=self.run_check).pack(side="left")
        ttk.Button(toolbar, text="导出体检卡 PNG", command=self.export_card).pack(side="left", padx=6)
        ttk.Button(toolbar, text="导出 Markdown", command=self.export_markdown).pack(side="left")
        ttk.Button(toolbar, text="复制摘要", command=self.copy_summary).pack(side="left", padx=6)
        ttk.Button(toolbar, text="打开数据目录", command=self.open_data_dir).pack(side="left")
        tk.Label(toolbar, textvariable=self.summary_var, bg=BG, fg=MUTED, font=(FONT, 9)).pack(
            side="right"
        )

        self.progress = ttk.Progressbar(self, mode="indeterminate")
        self.progress.pack(fill="x", pady=(0, 8))
        self.progress.pack_forget()

        top = tk.Frame(self, bg=BG)
        top.pack(fill="x", pady=(0, 10))

        score_card = tk.Frame(top, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=16, pady=12)
        score_card.pack(side="left", fill="y", padx=(0, 10))
        tk.Label(score_card, text="本周评分", bg=CARD, fg=MUTED, font=(FONT, 9)).pack(anchor="w")
        self.score_label = tk.Label(score_card, textvariable=self.score_var, bg=CARD, fg=TEXT, font=(FONT, 30, "bold"))
        self.score_label.pack(anchor="w", pady=(2, 0))
        self.score_level_label = tk.Label(
            score_card, textvariable=self.score_level_var, bg=CARD, fg=MUTED, font=(FONT, 9)
        )
        self.score_level_label.pack(anchor="w")

        metrics = tk.Frame(top, bg=BG)
        metrics.pack(side="left", fill="both", expand=True)
        self.metric_disk = self.make_metric(metrics, "C 盘可用", "—", "等待检查")
        self.metric_env = self.make_metric(metrics, "venv 环境", "—", "等待检查")
        self.metric_tasks = self.make_metric(metrics, "计划任务", "—", "等待检查")
        self.metric_gateway = self.make_metric(metrics, "magpie 网关", "—", "等待检查")
        metrics.grid_columnconfigure(0, weight=1)
        metrics.grid_columnconfigure(1, weight=1)
        metrics.grid_rowconfigure(0, weight=1)
        metrics.grid_rowconfigure(1, weight=1)
        self.metric_disk.grid(row=0, column=0, sticky="nsew", padx=(0, 5), pady=(0, 5))
        self.metric_env.grid(row=0, column=1, sticky="nsew", padx=(5, 0), pady=(0, 5))
        self.metric_tasks.grid(row=1, column=0, sticky="nsew", padx=(0, 5), pady=(5, 0))
        self.metric_gateway.grid(row=1, column=1, sticky="nsew", padx=(5, 0), pady=(5, 0))

        text_card = tk.Frame(self, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        text_card.pack(fill="both", expand=True)
        self.detail = tk.Text(
            text_card,
            wrap="word",
            bg="#FBFCFD",
            fg=TEXT,
            relief="flat",
            font=(FONT, 10),
            padx=12,
            pady=10,
            state="disabled",
        )
        detail_scroll = ttk.Scrollbar(text_card, orient="vertical", command=self.detail.yview)
        self.detail.configure(yscrollcommand=detail_scroll.set)
        self.detail.pack(side="left", fill="both", expand=True)
        detail_scroll.pack(side="right", fill="y")
        set_text(
            self.detail,
            "本机周检卡会以只读方式检查：\n\n"
            "  · C 盘剩余空间与重点目录\n"
            "  · python / py 当前指向、venv 数量与失效环境\n"
            "  · Windows 计划任务总数、失败项\n"
            "  · magpie 3425 / 3499 网关状态\n\n"
            "点击「开始体检」后生成卡片。不会删除或修改任何文件。",
        )

    def make_metric(self, parent, title: str, value: str, detail: str) -> tk.Frame:
        card = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=12, pady=10)
        tk.Label(card, text=title, bg=CARD, fg=MUTED, font=(FONT, 9)).pack(anchor="w")
        value_label = tk.Label(card, text=value, bg=CARD, fg=TEXT, font=(FONT, 15, "bold"))
        value_label.pack(anchor="w", pady=(2, 0))
        detail_label = tk.Label(card, text=detail, bg=CARD, fg=MUTED, font=(FONT, 8))
        detail_label.pack(anchor="w")
        card.value_label = value_label  # type: ignore[attr-defined]
        card.detail_label = detail_label  # type: ignore[attr-defined]
        return card

    def run_check(self) -> None:
        if self.checking:
            return
        self.checking = True
        self.summary_var.set("正在体检…")
        self.progress.pack(fill="x", pady=(0, 8))
        self.progress.start(12)
        self.app.set_status("正在扫描磁盘、环境和计划任务…")

        def progress(stage: str, message: str) -> None:
            self.after(0, lambda: self.summary_var.set(f"{stage} · {message}"))

        def worker() -> None:
            try:
                report = healthcheck.collect(progress=progress)
                self.after(0, lambda: self.on_result(report))
            except Exception as exc:  # noqa: BLE001
                error_text = str(exc)
                self.after(0, lambda: self.on_error(error_text))

        threading.Thread(target=worker, daemon=True).start()

    def on_result(self, report: dict) -> None:
        self.checking = False
        self.progress.stop()
        self.progress.pack_forget()
        self.report = report
        disk = report["disk"]
        env = report["env"]
        tasks = report["tasks"]
        gw = report["gateway"]
        self.score_var.set(str(report["score"]))
        self.score_level_var.set(f"{report['level']} · {len(report['warnings'])} 项关注")
        self.score_label.configure(
            fg=OK if report["score"] >= 90 else (WARN if report["score"] >= 75 else ERR)
        )
        self.score_level_label.configure(
            fg=OK if report["score"] >= 90 else (WARN if report["score"] >= 75 else ERR)
        )
        self.metric_disk.value_label.configure(text=f"{disk['free_gb']:.1f} GB")
        self.metric_disk.detail_label.configure(text=f"共 {disk['total_gb']:.1f} GB · 已用 {disk['used_pct']}%")
        self.metric_env.value_label.configure(text=f"{env['venv_total']} 个")
        self.metric_env.detail_label.configure(text=f"失效 {env['venv_broken']} · {env['python_version']}")
        self.metric_tasks.value_label.configure(text=f"{tasks['total']} 个")
        self.metric_tasks.detail_label.configure(text=f"失败 {tasks['failed']} · 非微软 {tasks['non_ms']}")
        self.metric_gateway.value_label.configure(text="正常" if gw["gateway_ok"] else "异常")
        self.metric_gateway.value_label.configure(fg=OK if gw["gateway_ok"] else ERR)
        self.metric_gateway.detail_label.configure(
            text=f"3499 {'正常' if gw['proxy_ok'] else '未启动'} · {gw['gateway_models'] if gw['gateway_models'] is not None else '—'} 模型"
        )
        set_text(self.detail, healthcheck.report_text(report))
        self.summary_var.set(f"上次体检 {report['generated_at']}")
        self.app.set_status("本机周检完成")

    def on_error(self, error: str) -> None:
        self.checking = False
        self.progress.stop()
        self.progress.pack_forget()
        self.summary_var.set("体检失败")
        messagebox.showerror("本机周检失败", error, parent=self)

    def export_card(self) -> None:
        if not self.report:
            messagebox.showinfo("还没有结果", "先点「开始体检」。", parent=self)
            return
        path = filedialog.asksaveasfilename(
            parent=self,
            title="保存本机周检卡",
            defaultextension=".png",
            filetypes=[("PNG 图片", "*.png")],
            initialfile=f"本机周检卡-{self.report['date']}.png",
        )
        if not path:
            return
        healthcheck.render_card(self.report, path)
        self.app.set_status(f"体检卡已保存：{path}")

    def export_markdown(self) -> None:
        if not self.report:
            messagebox.showinfo("还没有结果", "先点「开始体检」。", parent=self)
            return
        path = filedialog.asksaveasfilename(
            parent=self,
            title="保存本机周检报告",
            defaultextension=".md",
            filetypes=[("Markdown", "*.md")],
            initialfile=f"本机周检-{self.report['date']}.md",
        )
        if not path:
            return
        Path(path).write_text(healthcheck.report_markdown(self.report), encoding="utf-8-sig")
        self.app.set_status(f"体检报告已保存：{path}")

    def copy_summary(self) -> None:
        if not self.report:
            return
        self.clipboard_clear()
        self.clipboard_append(healthcheck.report_text(self.report))
        self.app.set_status("体检摘要已复制")

    def open_data_dir(self) -> None:
        os.startfile(str(APP_DIR))


class ToolboxApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{APP_NAME} {APP_VERSION}")
        self.configure(bg=BG)
        self.minsize(1040, 700)
        self.geometry(self.load_geometry())
        self.apply_theme()
        self.set_window_icon()

        self.session_index = SessionIndex(APP_DIR / "index.db", default_sessions_root())
        self.watcher_service = WatcherService(APP_DIR / "watchers.json")

        self.status_var = tk.StringVar(value="就绪")
        self.build_header()
        self.build_tabs()
        self.build_statusbar()

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.bind("<Control-f>", lambda _event: self.focus_search())
        self.bind("<F5>", lambda _event: self.refresh_current())

    def apply_theme(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", font=(FONT, 10), background=BG, foreground=TEXT)
        style.configure("TFrame", background=BG)
        style.configure("TLabel", background=BG, foreground=TEXT)
        style.configure("TButton", font=(FONT, 10), padding=(10, 6))
        style.configure(
            "Accent.TButton",
            font=(FONT, 10, "bold"),
            padding=(14, 6),
            background=ACCENT,
            foreground="#FFFFFF",
            borderwidth=0,
        )
        style.map(
            "Accent.TButton",
            background=[("active", ACCENT_DARK), ("pressed", ACCENT_DARK)],
            foreground=[("disabled", "#E5E7EB")],
        )
        style.configure("TEntry", padding=4)
        style.configure("TCombobox", padding=4)
        style.configure("Treeview", rowheight=28, background=CARD, fieldbackground=CARD, borderwidth=0)
        style.configure(
            "Treeview.Heading",
            font=(FONT, 9, "bold"),
            background="#EEF2F5",
            foreground=TEXT,
            relief="flat",
        )
        style.map("Treeview", background=[("selected", "#DBEAFE")], foreground=[("selected", "#0C4A6E")])
        style.configure("TNotebook", background=BG, borderwidth=0)
        style.configure("TNotebook.Tab", font=(FONT, 10), padding=(18, 8))
        style.map("TNotebook.Tab", background=[("selected", CARD)], foreground=[("selected", ACCENT_DARK)])
        style.configure("TCheckbutton", background=BG)

    def set_window_icon(self) -> None:
        icon = resource_path("app.ico")
        if icon.exists():
            try:
                self.iconbitmap(str(icon))
            except tk.TclError:
                pass

    def load_geometry(self) -> str:
        try:
            data = json.loads(ui_file().read_text(encoding="utf-8"))
            geometry = data.get("geometry")
            if geometry:
                return geometry
        except (OSError, json.JSONDecodeError):
            pass
        return "1180x760"

    def save_geometry(self) -> None:
        try:
            data = {}
            if ui_file().exists():
                data = json.loads(ui_file().read_text(encoding="utf-8"))
            data["geometry"] = self.geometry()
            ui_file().write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except (OSError, json.JSONDecodeError):
            pass

    def build_header(self) -> None:
        header = tk.Frame(self, bg=HEADER_BG, height=76)
        header.pack(fill="x")
        header.pack_propagate(False)
        left = tk.Frame(header, bg=HEADER_BG)
        left.pack(side="left", fill="y", padx=20, pady=12)
        tk.Label(
            left,
            text=APP_NAME,
            bg=HEADER_BG,
            fg="#FFFFFF",
            font=(FONT, 18, "bold"),
        ).pack(anchor="w")
        tk.Label(
            left,
            text="话题检索 · 任务看守 · 定时任务 · 网关体检 · 本机周检",
            bg=HEADER_BG,
            fg="#A5D8E4",
            font=(FONT, 9),
        ).pack(anchor="w")
        right = tk.Frame(header, bg=HEADER_BG)
        right.pack(side="right", fill="y", padx=20, pady=12)
        tk.Label(
            right,
            text="本地运行 · 数据不出机",
            bg=HEADER_BG,
            fg="#A5D8E4",
            font=(FONT, 9),
        ).pack(anchor="e")
        tk.Label(
            right,
            text=f"v{APP_VERSION}",
            bg=HEADER_BG,
            fg="#7FB6C4",
            font=(FONT, 8),
        ).pack(anchor="e")

    def build_tabs(self) -> None:
        container = tk.Frame(self, bg=BG)
        container.pack(fill="both", expand=True, padx=12, pady=(10, 0))
        self.notebook = ttk.Notebook(container)
        self.notebook.pack(fill="both", expand=True)
        self.tab_sessions = SessionTab(self.notebook, self)
        self.tab_watchers = WatcherTab(self.notebook, self)
        self.tab_tasks = TasksTab(self.notebook, self)
        self.tab_gateway = GatewayTab(self.notebook, self)
        self.tab_health = HealthTab(self.notebook, self)
        self.notebook.add(self.tab_sessions, text="  话题检索  ")
        self.notebook.add(self.tab_watchers, text="  长任务看守  ")
        self.notebook.add(self.tab_tasks, text="  定时任务  ")
        self.notebook.add(self.tab_gateway, text="  网关体检  ")
        self.notebook.add(self.tab_health, text="  本机周检  ")
        self.notebook.select(0)
        self.notebook.bind("<<NotebookTabChanged>>", self.on_tab_changed)

    def on_tab_changed(self, _event=None) -> None:
        widget = self.notebook.nametowidget(self.notebook.select())
        if isinstance(widget, BaseTab):
            widget.on_show()

    def build_statusbar(self) -> None:
        bar = tk.Frame(self, bg="#E9EDF1", height=26)
        bar.pack(fill="x", side="bottom")
        bar.pack_propagate(False)
        tk.Label(
            bar,
            textvariable=self.status_var,
            bg="#E9EDF1",
            fg="#4B5563",
            font=(FONT, 8),
            anchor="w",
        ).pack(side="left", fill="x", expand=True, padx=12)
        tk.Label(
            bar,
            text=f"数据目录：{APP_DIR}",
            bg="#E9EDF1",
            fg="#9CA3AF",
            font=(FONT, 8),
        ).pack(side="right", padx=12)

    def set_status(self, text: str) -> None:
        self.status_var.set(text)

    def flash_window(self) -> None:
        try:
            self.attributes("-topmost", True)
            self.after(600, lambda: self.attributes("-topmost", False))
        except tk.TclError:
            pass

    def focus_search(self) -> None:
        self.notebook.select(self.tab_sessions)
        self.tab_sessions.search_entry.focus_set()
        self.tab_sessions.search_entry.select_range(0, "end")

    def refresh_current(self) -> None:
        widget = self.notebook.nametowidget(self.notebook.select())
        if widget is self.tab_watchers:
            self.tab_watchers.refresh_all()
        elif widget is self.tab_tasks:
            self.tab_tasks.refresh()
        elif widget is self.tab_gateway:
            self.tab_gateway.run_check()
        elif widget is self.tab_health:
            self.tab_health.run_check()
        elif widget is self.tab_sessions:
            self.tab_sessions.start_index_update()

    def on_close(self) -> None:
        self.save_geometry()
        self.session_index.close()
        self.destroy()


def main() -> None:
    try:
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001
            pass
        app = ToolboxApp()
        app.mainloop()
    except Exception:  # noqa: BLE001
        import traceback

        try:
            (APP_DIR / "crash.log").write_text(traceback.format_exc(), encoding="utf-8")
        except OSError:
            pass
        raise


if __name__ == "__main__":
    main()

