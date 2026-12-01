"""LocalPalace GUI — Tkinter desktop client for the local AI memory palace.

A zero-dependency desktop front end over the existing Store / Memory / Chat
modules. All data stays in ~/.localpalace/localpalace.db (or LOCALPALACE_DB).

Launch:
    python -m localpalace gui
"""

from __future__ import annotations

import json
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog
from typing import Optional

from .store import open_store, Store, Message
from .memory import Memory
from .chat import Chat
from .ollama_client import OllamaClient, OllamaError, pick_chat_model
from .hardware import diagnose, detect_machine
from .harness import Harness, HarnessTask
from .tools import TOOLS


THEMES = {
    "light": {
        "bg": "#f8fafc",
        "surface": "#ffffff",
        "surface_alt": "#f1f5f9",
        "fg": "#0f172a",
        "muted": "#475569",
        "accent": "#4f46e5",
        "user": "#1d4ed8",
        "assistant": "#0f766e",
        "border": "#cbd5e1",
    },
    "dark": {
        "bg": "#0b0f19",
        "surface": "#131926",
        "surface_alt": "#1a2233",
        "fg": "#f1f5f9",
        "muted": "#94a3b8",
        "accent": "#818cf8",
        "user": "#93c5fd",
        "assistant": "#5eead4",
        "border": "#2a364f",
    },
}


class LocalPalaceApp(tk.Tk):
    """Main LocalPalace window."""

    def __init__(self) -> None:
        super().__init__()
        self.title("LocalPalace — local AI memory palace")
        self.geometry("1180x740")
        self.minsize(880, 560)

        self.store: Store = open_store()
        self.memory = Memory(self.store)
        self.ollama: Optional[OllamaClient] = OllamaClient()
        self.chat = Chat(self.store, self.ollama, default_wing="default")

        self._current_conversation: Optional[int] = None
        self._current_message: Optional[Message] = None
        self._theme_name: str = "dark"

        self._style = ttk.Style(self)
        if "clam" in self._style.theme_names():
            self._style.theme_use("clam")

        self._build_ui()
        self._apply_theme(self._theme_name)
        self._refresh_palace()
        self._refresh_conversations()
        self._refresh_models_async()

        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ── theme ──────────────────────────────────────────────────────

    def _apply_theme(self, name: str) -> None:
        self._theme_name = name
        t = THEMES[name]
        self.configure(bg=t["bg"])

        self._style.configure(".", background=t["bg"], foreground=t["fg"], fieldbackground=t["surface"])
        self._style.configure("TFrame", background=t["bg"])
        self._style.configure("TLabel", background=t["bg"], foreground=t["fg"])
        self._style.configure("TButton", background=t["surface_alt"], foreground=t["fg"], bordercolor=t["border"], padding=5)
        self._style.map("TButton", background=[("active", t["border"])])
        self._style.configure("TEntry", fieldbackground=t["surface"], foreground=t["fg"], insertcolor=t["fg"])
        self._style.configure("TCombobox", fieldbackground=t["surface"], foreground=t["fg"])
        self._style.configure("TCheckbutton", background=t["bg"], foreground=t["fg"])
        self._style.configure("TNotebook", background=t["bg"], bordercolor=t["border"])
        self._style.configure("TNotebook.Tab", background=t["surface_alt"], foreground=t["muted"], padding=(10, 5))
        self._style.map("TNotebook.Tab", background=[("selected", t["surface"])], foreground=[("selected", t["fg"])])
        self._style.configure("Treeview", background=t["surface"], fieldbackground=t["surface"], foreground=t["fg"], rowheight=24)
        self._style.configure("Treeview.Heading", background=t["surface_alt"], foreground=t["fg"])

        for widget in (self.msg_text, self.harness_output):
            widget.configure(
                bg=t["surface"],
                fg=t["fg"],
                insertbackground=t["fg"],
                selectbackground=t["accent"],
                relief=tk.FLAT,
                highlightthickness=1,
                highlightbackground=t["border"],
            )

        self.msg_text.tag_configure("role_user", foreground=t["user"], font=("Consolas", 11, "bold"))
        self.msg_text.tag_configure("role_assistant", foreground=t["assistant"], font=("Consolas", 11, "bold"))
        self.msg_text.tag_configure("role_system", foreground=t["muted"], font=("Consolas", 10, "italic"))
        self.msg_text.tag_configure("meta", foreground=t["muted"], font=("Consolas", 9))

        if hasattr(self, "theme_btn"):
            self.theme_btn.configure(text="Light theme" if name == "dark" else "Dark theme")

    def _toggle_theme(self) -> None:
        self._apply_theme("light" if self._theme_name == "dark" else "dark")

    # ── layout ─────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        menubar = tk.Menu(self)
        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="New conversation", command=self._new_conversation)
        file_menu.add_command(label="Hardware diagnostics", command=self._show_hardware)
        file_menu.add_separator()
        file_menu.add_command(label="Exit", command=self._on_close)
        menubar.add_cascade(label="File", menu=file_menu)

        tools_menu = tk.Menu(menubar, tearoff=0)
        tools_menu.add_command(label="Mine conversation → palace", command=self._mine_prompt)
        tools_menu.add_command(label="Refresh all", command=self._refresh_all)
        tools_menu.add_command(label="Refresh models", command=self._refresh_models_async)
        tools_menu.add_separator()
        tools_menu.add_command(label="Toggle Light/Dark theme", command=self._toggle_theme)
        menubar.add_cascade(label="Tools", menu=tools_menu)
        self.config(menu=menubar)

        # Top search + model bar
        top_frame = ttk.Frame(self)
        top_frame.pack(side=tk.TOP, fill=tk.X, padx=8, pady=6)

        ttk.Label(top_frame, text="Search:").pack(side=tk.LEFT)
        self.search_var = tk.StringVar()
        search_entry = ttk.Entry(top_frame, textvariable=self.search_var)
        search_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 6))
        search_entry.bind("<Return>", lambda _e: self._search())

        self.semantic_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(top_frame, text="Semantic", variable=self.semantic_var).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(top_frame, text="Search", command=self._search).pack(side=tk.LEFT)
        ttk.Button(top_frame, text="Clear", command=self._clear_search).pack(side=tk.LEFT, padx=(4, 12))

        ttk.Label(top_frame, text="Model:").pack(side=tk.LEFT)
        self.model_var = tk.StringVar()
        self.model_combo = ttk.Combobox(top_frame, textvariable=self.model_var, state="readonly", width=24)
        self.model_combo.pack(side=tk.LEFT, padx=(4, 4))
        ttk.Button(top_frame, text="↻", width=3, command=self._refresh_models_async).pack(side=tk.LEFT, padx=(0, 6))

        self.theme_btn = ttk.Button(top_frame, text="Light theme", command=self._toggle_theme)
        self.theme_btn.pack(side=tk.LEFT)

        # Paned window: left navigation | right content
        paned = ttk.PanedWindow(self, orient=tk.HORIZONTAL)
        paned.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=6, pady=(0, 4))

        # ── Left: palace + conversations ──────────────────────────
        left = ttk.Frame(paned, width=360)
        paned.add(left, weight=1)

        left_nb = ttk.Notebook(left)
        left_nb.pack(fill=tk.BOTH, expand=True)

        # Palace tab
        palace_frame = ttk.Frame(left_nb)
        left_nb.add(palace_frame, text="Palace")

        ttk.Label(palace_frame, text="Wings → Rooms → Messages",
                  font=("TkDefaultFont", 10, "bold")).pack(anchor=tk.W, padx=6, pady=(6, 2))
        palace_tree_wrap = ttk.Frame(palace_frame)
        palace_tree_wrap.pack(fill=tk.BOTH, expand=True, padx=6, pady=4)
        self.palace_tree = ttk.Treeview(palace_tree_wrap, columns=("count",), show="tree headings")
        self.palace_tree.heading("#0", text="Name")
        self.palace_tree.heading("count", text="Msgs")
        self.palace_tree.column("count", width=50, anchor=tk.E)
        palace_scroll = ttk.Scrollbar(palace_tree_wrap, orient=tk.VERTICAL, command=self.palace_tree.yview)
        self.palace_tree.configure(yscrollcommand=palace_scroll.set)
        self.palace_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        palace_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.palace_tree.bind("<<TreeviewSelect>>", self._on_palace_select)
        self.palace_tree.bind("<Double-1>", self._on_palace_double)

        palace_btns = ttk.Frame(palace_frame)
        palace_btns.pack(fill=tk.X, padx=6, pady=4)
        ttk.Button(palace_btns, text="New wing", command=self._new_wing).pack(side=tk.LEFT)
        ttk.Button(palace_btns, text="New room", command=self._new_room).pack(side=tk.LEFT, padx=(4, 0))
        ttk.Button(palace_btns, text="Refresh", command=self._refresh_palace).pack(side=tk.RIGHT)

        # Conversations tab
        conv_frame = ttk.Frame(left_nb)
        left_nb.add(conv_frame, text="Conversations")

        ttk.Label(conv_frame, text="Recent conversations",
                  font=("TkDefaultFont", 10, "bold")).pack(anchor=tk.W, padx=6, pady=(6, 2))
        conv_tree_wrap = ttk.Frame(conv_frame)
        conv_tree_wrap.pack(fill=tk.BOTH, expand=True, padx=6, pady=4)
        self.conv_tree = ttk.Treeview(
            conv_tree_wrap,
            columns=("updated", "msgs"),
            show="tree headings",
        )
        self.conv_tree.heading("#0", text="Title")
        self.conv_tree.heading("updated", text="Updated")
        self.conv_tree.heading("msgs", text="Msgs")
        self.conv_tree.column("updated", width=120, anchor=tk.E)
        self.conv_tree.column("msgs", width=45, anchor=tk.E)
        conv_scroll = ttk.Scrollbar(conv_tree_wrap, orient=tk.VERTICAL, command=self.conv_tree.yview)
        self.conv_tree.configure(yscrollcommand=conv_scroll.set)
        self.conv_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        conv_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.conv_tree.bind("<<TreeviewSelect>>", self._on_conv_select)

        conv_btns = ttk.Frame(conv_frame)
        conv_btns.pack(fill=tk.X, padx=6, pady=4)
        ttk.Button(conv_btns, text="New", command=self._new_conversation).pack(side=tk.LEFT)
        ttk.Button(conv_btns, text="Rename", command=self._rename_selected_conv).pack(side=tk.LEFT, padx=(4, 0))
        ttk.Button(conv_btns, text="Mine", command=self._mine_prompt).pack(side=tk.LEFT, padx=(4, 0))
        ttk.Button(conv_btns, text="Delete", command=self._delete_selected_conv).pack(side=tk.RIGHT)

        # ── Right: message content + search + harness ─────────────
        right = ttk.Frame(paned)
        paned.add(right, weight=2)

        self.right_nb = ttk.Notebook(right)
        self.right_nb.pack(fill=tk.BOTH, expand=True)

        # Messages tab
        msg_frame = ttk.Frame(self.right_nb)
        self.right_nb.add(msg_frame, text="Messages")

        msg_wrap = ttk.Frame(msg_frame)
        msg_wrap.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)
        self.msg_text = tk.Text(msg_wrap, wrap=tk.WORD, state=tk.DISABLED,
                                font=("Consolas", 11), padx=10, pady=10)
        msg_scroll = ttk.Scrollbar(msg_wrap, orient=tk.VERTICAL, command=self.msg_text.yview)
        self.msg_text.configure(yscrollcommand=msg_scroll.set)
        self.msg_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        msg_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        # Search results tab
        search_frame_inner = ttk.Frame(self.right_nb)
        self.right_nb.add(search_frame_inner, text="Search results")

        search_wrap = ttk.Frame(search_frame_inner)
        search_wrap.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)
        self.search_list = ttk.Treeview(
            search_wrap,
            columns=("where", "score"),
            show="tree headings",
        )
        self.search_list.heading("#0", text="Preview (double-click to open conversation)")
        self.search_list.heading("where", text="Location")
        self.search_list.heading("score", text="Score")
        self.search_list.column("where", width=150)
        self.search_list.column("score", width=65, anchor=tk.E)
        search_scroll = ttk.Scrollbar(search_wrap, orient=tk.VERTICAL, command=self.search_list.yview)
        self.search_list.configure(yscrollcommand=search_scroll.set)
        self.search_list.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        search_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.search_list.bind("<<TreeviewSelect>>", self._on_search_select)
        self.search_list.bind("<Double-1>", self._on_search_double)

        # Harness tab
        harness_frame = ttk.Frame(self.right_nb)
        self.right_nb.add(harness_frame, text="Harness")

        ttk.Label(harness_frame, text="Agent objective:").pack(anchor=tk.W, padx=6, pady=(6, 2))
        self.harness_obj = tk.StringVar()
        obj_entry = ttk.Entry(harness_frame, textvariable=self.harness_obj)
        obj_entry.pack(fill=tk.X, padx=6, pady=2)
        obj_entry.bind("<Return>", lambda _e: self._run_harness())

        harness_btns = ttk.Frame(harness_frame)
        harness_btns.pack(fill=tk.X, padx=6, pady=4)
        self.harness_run_btn = ttk.Button(harness_btns, text="Run Agent", command=self._run_harness)
        self.harness_run_btn.pack(side=tk.LEFT)
        ttk.Button(harness_btns, text="List Tools", command=self._list_harness_tools).pack(side=tk.LEFT, padx=(4, 0))
        ttk.Button(harness_btns, text="Clear", command=self._clear_harness).pack(side=tk.LEFT, padx=(4, 12))
        ttk.Label(harness_btns, text="num_ctx:").pack(side=tk.LEFT)
        self.harness_ctx_var = tk.StringVar(value="4096")
        ttk.Combobox(
            harness_btns,
            textvariable=self.harness_ctx_var,
            values=["4096", "8192", "16384"],
            state="readonly",
            width=8,
        ).pack(side=tk.LEFT, padx=(4, 0))

        harness_wrap = ttk.Frame(harness_frame)
        harness_wrap.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)
        self.harness_output = tk.Text(harness_wrap, wrap=tk.WORD, state=tk.DISABLED,
                                      font=("Consolas", 10), padx=8, pady=8)
        harness_scroll = ttk.Scrollbar(harness_wrap, orient=tk.VERTICAL, command=self.harness_output.yview)
        self.harness_output.configure(yscrollcommand=harness_scroll.set)
        self.harness_output.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        harness_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        # ── Bottom: chat input ────────────────────────────────────
        chat_frame = ttk.Frame(self)
        chat_frame.pack(side=tk.BOTTOM, fill=tk.X, padx=8, pady=6)

        ttk.Label(chat_frame, text="Wing:").pack(side=tk.LEFT)
        self.wing_var = tk.StringVar(value="default")
        ttk.Entry(chat_frame, textvariable=self.wing_var, width=12).pack(side=tk.LEFT, padx=(4, 8))

        ttk.Label(chat_frame, text="Message:").pack(side=tk.LEFT)
        self.chat_var = tk.StringVar()
        self.chat_entry = ttk.Entry(chat_frame, textvariable=self.chat_var)
        self.chat_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 6))
        self.chat_entry.bind("<Return>", lambda _e: self._send_chat())
        self.send_btn = ttk.Button(chat_frame, text="Send", command=self._send_chat)
        self.send_btn.pack(side=tk.LEFT)
        ttk.Button(chat_frame, text="Ollama status", command=self._ollama_status).pack(side=tk.LEFT, padx=(6, 0))

        self.status_var = tk.StringVar(value=f"Ready · DB: {self.store.db_path}")
        ttk.Label(self, textvariable=self.status_var, relief=tk.SUNKEN,
                  anchor=tk.W).pack(side=tk.BOTTOM, fill=tk.X, padx=4, pady=(0, 2))

    # ── model refresh ─────────────────────────────────────────────

    def _refresh_models_async(self) -> None:
        def _run() -> None:
            try:
                tags = self.ollama.tags() if self.ollama else []
                names = [t.name for t in tags]
                self.after(0, lambda: self._set_models(names, None))
            except OllamaError as exc:
                self.after(0, lambda: self._set_models([], str(exc)))

        threading.Thread(target=_run, daemon=True).start()

    def _set_models(self, names: list[str], err: Optional[str]) -> None:
        current = self.model_var.get()
        self.model_combo["values"] = names
        if names:
            if current in names:
                self.model_var.set(current)
            else:
                self.model_var.set(names[0])
            self.status_var.set(f"Ollama online · {len(names)} model(s) · DB: {self.store.db_path}")
        else:
            self.model_var.set("")
            if err:
                self.status_var.set(f"Ollama unreachable ({err})")
            else:
                self.status_var.set("Ollama online, no models pulled")

    # ── palace refresh ────────────────────────────────────────────

    def _refresh_palace(self) -> None:
        self.palace_tree.delete(*self.palace_tree.get_children())
        try:
            palace = self.memory.list_palace()
        except Exception as exc:  # pragma: no cover - defensive UI
            messagebox.showerror("Palace error", f"Could not list palace: {exc}")
            return
        for wing, rooms in palace:
            wid = self.palace_tree.insert("", tk.END, text=wing.name, open=True,
                                          values=(len(rooms),))
            wing_msg_count = 0
            for room in rooms:
                msgs = self.store.list_drawer_messages(room.id, limit=1000)
                wing_msg_count += len(msgs)
                rid = self.palace_tree.insert(wid, tk.END, text=room.name,
                                              values=(len(msgs),))
                for msg in msgs[:50]:
                    preview = msg.content.replace("\n", " ")[:60]
                    self.palace_tree.insert(rid, tk.END,
                                            text=f"[{msg.role}] {preview}",
                                            values=(msg.id,))
            self.palace_tree.item(wid, values=(wing_msg_count,))

    def _refresh_conversations(self) -> None:
        self.conv_tree.delete(*self.conv_tree.get_children())
        try:
            convs = self.store.list_conversations(limit=100)
        except Exception as exc:  # pragma: no cover - defensive UI
            messagebox.showerror("Conversation error", f"Could not list conversations: {exc}")
            return
        for c in convs:
            msgs = self.store.list_messages(c.id, limit=500)
            updated = time.strftime("%Y-%m-%d %H:%M", time.localtime(c.updated_at))
            self.conv_tree.insert("", tk.END, text=c.title or "(untitled)",
                                  values=(updated, len(msgs)), tags=(str(c.id),))

    def _refresh_all(self) -> None:
        self._refresh_palace()
        self._refresh_conversations()
        self._refresh_models_async()
        self.status_var.set("Refreshed")

    # ── selection handlers ────────────────────────────────────────

    def _on_palace_select(self, _event) -> None:
        sel = self.palace_tree.selection()
        if not sel:
            return
        values = self.palace_tree.item(sel[0], "values")
        if not values:
            return
        try:
            msg_id = int(values[0])
        except (ValueError, TypeError):
            return
        msg = self.store.get_message(msg_id)
        if msg:
            self._show_message(msg)

    def _on_palace_double(self, _event) -> None:
        sel = self.palace_tree.selection()
        if not sel:
            return
        values = self.palace_tree.item(sel[0], "values")
        try:
            msg_id = int(values[0])
        except (ValueError, TypeError):
            return
        msg = self.store.get_message(msg_id)
        if msg:
            self._open_conversation(msg.conversation_id)

    def _on_conv_select(self, _event) -> None:
        sel = self.conv_tree.selection()
        if not sel:
            return
        tags = self.conv_tree.item(sel[0], "tags")
        if not tags:
            return
        try:
            conv_id = int(tags[0])
        except ValueError:
            return
        self._open_conversation(conv_id)

    def _on_search_select(self, _event) -> None:
        sel = self.search_list.selection()
        if not sel:
            return
        values = self.search_list.item(sel[0], "values")
        if not values or len(values) < 3:
            return
        try:
            msg_id = int(values[2])
        except (ValueError, TypeError):
            return
        msg = self.store.get_message(msg_id)
        if msg:
            self._show_message(msg)

    def _on_search_double(self, _event) -> None:
        sel = self.search_list.selection()
        if not sel:
            return
        values = self.search_list.item(sel[0], "values")
        if not values or len(values) < 3:
            return
        try:
            msg_id = int(values[2])
        except (ValueError, TypeError):
            return
        msg = self.store.get_message(msg_id)
        if msg:
            self._open_conversation(msg.conversation_id)

    # ── actions ───────────────────────────────────────────────────

    def _open_conversation(self, conv_id: int) -> None:
        convo = self.store.get_conversation(conv_id)
        if convo is None:
            messagebox.showerror("Error", f"Conversation {conv_id} not found")
            return
        self._current_conversation = conv_id
        self.title(f"LocalPalace — {convo.title or '(untitled)'} (id={conv_id})")
        msgs = self.store.list_messages(conv_id)
        self._render_messages(msgs)
        self.right_nb.select(0)
        self.status_var.set(f"Conversation {conv_id}: {len(msgs)} messages")

    def _render_messages(self, msgs) -> None:
        self.msg_text.configure(state=tk.NORMAL)
        self.msg_text.delete("1.0", tk.END)
        for m in msgs:
            tag = f"role_{m.role}" if m.role in ("user", "assistant", "system") else "role_system"
            model_info = f" · {m.model}" if m.model else ""
            header = f"--- {m.role.upper()}{model_info} ({self._ts(m.created_at)}) ---\n"
            self.msg_text.insert(tk.END, header, tag)
            self.msg_text.insert(tk.END, m.content + "\n\n")
        self.msg_text.configure(state=tk.DISABLED)
        self.msg_text.see(tk.END)

    def _show_message(self, msg: Message) -> None:
        self._current_message = msg
        self.msg_text.configure(state=tk.NORMAL)
        self.msg_text.delete("1.0", tk.END)
        tag = f"role_{msg.role}" if msg.role in ("user", "assistant", "system") else "role_system"
        self.msg_text.insert(tk.END, f"--- {msg.role.upper()} ---\n", tag)
        self.msg_text.insert(tk.END, f"Conversation: {msg.conversation_id}  |  Time: {self._ts(msg.created_at)}\n", "meta")
        locs = self.store.message_locations(msg.id)
        if locs:
            self.msg_text.insert(tk.END, "Filed: " + "; ".join(f"{w}/{r}" for w, r in locs) + "\n", "meta")
        self.msg_text.insert(tk.END, "\n" + msg.content + "\n")
        self.msg_text.configure(state=tk.DISABLED)
        self.right_nb.select(0)

    def _new_conversation(self) -> None:
        title = simpledialog.askstring("New conversation", "Title (optional):", parent=self)
        if title is None:
            return
        convo = self.store.create_conversation(title or "")
        self._current_conversation = convo.id
        self.title(f"LocalPalace — {convo.title or '(untitled)'} (id={convo.id})")
        self._render_messages([])
        self._refresh_conversations()
        self.status_var.set(f"New conversation {convo.id}")

    def _selected_conv_id(self) -> Optional[int]:
        sel = self.conv_tree.selection()
        if not sel:
            return self._current_conversation
        tags = self.conv_tree.item(sel[0], "tags")
        if not tags:
            return self._current_conversation
        try:
            return int(tags[0])
        except ValueError:
            return self._current_conversation

    def _rename_selected_conv(self) -> None:
        conv_id = self._selected_conv_id()
        if conv_id is None:
            messagebox.showinfo("Rename", "Select a conversation first.")
            return
        convo = self.store.get_conversation(conv_id)
        if not convo:
            return
        new_title = simpledialog.askstring("Rename conversation", "New title:", initialvalue=convo.title, parent=self)
        if new_title is None:
            return
        self.store.update_conversation(conv_id, title=new_title)
        if self._current_conversation == conv_id:
            self.title(f"LocalPalace — {new_title or '(untitled)'} (id={conv_id})")
        self._refresh_conversations()

    def _delete_selected_conv(self) -> None:
        conv_id = self._selected_conv_id()
        if conv_id is None:
            messagebox.showinfo("Delete", "Select a conversation first.")
            return
        if not messagebox.askyesno("Delete conversation", f"Delete conversation {conv_id}?"):
            return
        self.store.delete_conversation(conv_id)
        if self._current_conversation == conv_id:
            self._current_conversation = None
            self.title("LocalPalace — local AI memory palace")
            self._render_messages([])
        self._refresh_conversations()
        self._refresh_palace()
        self.status_var.set(f"Deleted conversation {conv_id}")

    def _new_wing(self) -> None:
        name = simpledialog.askstring("New wing", "Wing name:", parent=self)
        if not name:
            return
        try:
            self.store.get_or_create_wing(name.strip())
            self._refresh_palace()
            self.status_var.set(f"Wing '{name.strip()}' ready")
        except Exception as exc:
            messagebox.showerror("Error", f"Could not create wing: {exc}")

    def _new_room(self) -> None:
        wing_name = simpledialog.askstring("New room", "Wing name:", initialvalue=self.wing_var.get().strip() or "default", parent=self)
        if not wing_name:
            return
        room_name = simpledialog.askstring("New room", "Room name:", parent=self)
        if not room_name:
            return
        try:
            self.store.get_or_create_room(wing_name.strip(), room_name.strip())
            self._refresh_palace()
            self.status_var.set(f"Room '{wing_name.strip()}/{room_name.strip()}' ready")
        except Exception as exc:
            messagebox.showerror("Error", f"Could not create room: {exc}")

    def _mine_prompt(self) -> None:
        convs = self.store.list_conversations(limit=50)
        if not convs:
            messagebox.showinfo("Mine", "No conversations to mine.")
            return
        default_id = str(self._selected_conv_id() or convs[0].id)
        lines = "\n".join(f"{c.id}: {c.title or '(untitled)'}" for c in convs[:15])
        sel = simpledialog.askstring("Mine conversation",
                                     f"Enter conversation id to mine:\n{lines}",
                                     initialvalue=default_id, parent=self)
        if sel is None:
            return
        try:
            conv_id = int(sel.strip())
        except ValueError:
            messagebox.showerror("Error", "Invalid conversation id")
            return
        wing = simpledialog.askstring("Mine conversation",
                                      "Wing name (default 'mined'):",
                                      initialvalue=self.wing_var.get().strip() or "mined",
                                      parent=self)
        if wing is None:
            return
        wing = wing.strip() or "mined"
        try:
            result = self.memory.file_conversation(conv_id, wing)
            messagebox.showinfo("Mined",
                                f"Filed {result.filed} messages "
                                f"({result.duplicates} already filed, {result.skipped} empty) "
                                f"into wing '{wing}'")
            self._refresh_palace()
            self._refresh_conversations()
        except Exception as exc:
            messagebox.showerror("Error", f"Mine failed: {exc}")

    def _search(self) -> None:
        query = self.search_var.get().strip()
        if not query:
            return
        wing = None
        room = None
        sel = self.palace_tree.selection()
        if sel:
            item = sel[0]
            text = self.palace_tree.item(item, "text")
            parent = self.palace_tree.parent(item)
            if parent and not self.palace_tree.parent(parent):
                room = text
                wing = self.palace_tree.item(parent, "text")
            elif not parent:
                wing = text
        use_semantic = bool(self.semantic_var.get())
        try:
            results = self.memory.search_palace(query, wing=wing, room=room,
                                                limit=50, semantic=use_semantic)
        except OllamaError:
            results = self.memory.search_palace(query, wing=wing, room=room,
                                                limit=50, semantic=False)
        except Exception as exc:
            messagebox.showerror("Search error", str(exc))
            return
        self.search_list.delete(*self.search_list.get_children())
        for msg, score in results:
            preview = msg.content.replace("\n", " ")[:70]
            locs = self.store.message_locations(msg.id)
            where = "; ".join(f"{w}/{r}" for w, r in locs) or "unfiled"
            score_txt = f"{score:.2f}" if score else "fts"
            self.search_list.insert("", tk.END, text=preview,
                                    values=(where, score_txt, msg.id))
        self.right_nb.select(1)
        self.status_var.set(f"Search '{query}': {len(results)} results")

    def _clear_search(self) -> None:
        self.search_var.set("")
        self.search_list.delete(*self.search_list.get_children())

    def _send_chat(self) -> None:
        text = self.chat_var.get().strip()
        if not text:
            return
        if self._current_conversation is None:
            convo = self.store.create_conversation(text[:50])
            self._current_conversation = convo.id
            self.title(f"LocalPalace — {convo.title} (id={convo.id})")
            self._refresh_conversations()

        selected_model = self.model_var.get().strip() or None
        wing = self.wing_var.get().strip() or self.chat.default_wing

        self.send_btn.configure(state=tk.DISABLED)
        self.chat_entry.configure(state=tk.DISABLED)
        self.status_var.set(f"Sending ({selected_model or 'auto'})…")
        self.update_idletasks()

        def _run() -> None:
            try:
                turn = self.chat.send(
                    self._current_conversation,
                    text,
                    model=selected_model,
                    wing=wing,
                )
                self.after(0, lambda: self._chat_done(turn))
            except OllamaError as exc:
                self.after(0, lambda: self._chat_error(str(exc)))
            except Exception as exc:  # pragma: no cover - defensive UI
                self.after(0, lambda: self._chat_error(str(exc)))

        threading.Thread(target=_run, daemon=True).start()

    def _chat_done(self, turn) -> None:
        self.chat_var.set("")
        self.send_btn.configure(state=tk.NORMAL)
        self.chat_entry.configure(state=tk.NORMAL)
        self.chat_entry.focus()
        msgs = self.store.list_messages(self._current_conversation)
        self._render_messages(msgs)
        self._refresh_palace()
        self._refresh_conversations()
        where = f" → {turn.room}" if turn.filed and turn.room else ""
        self.status_var.set(
            f"Sent. Model: {turn.model}" + (f", filed{where}" if turn.filed else ", not filed")
        )

    def _chat_error(self, err: str) -> None:
        self.send_btn.configure(state=tk.NORMAL)
        self.chat_entry.configure(state=tk.NORMAL)
        messagebox.showerror("Chat error", err)
        self.status_var.set("Chat failed")

    # ── harness ───────────────────────────────────────────────────

    def _harness_append(self, text: str) -> None:
        self.harness_output.configure(state=tk.NORMAL)
        self.harness_output.insert(tk.END, text + "\n")
        self.harness_output.configure(state=tk.DISABLED)
        self.harness_output.see(tk.END)

    def _clear_harness(self) -> None:
        self.harness_output.configure(state=tk.NORMAL)
        self.harness_output.delete("1.0", tk.END)
        self.harness_output.configure(state=tk.DISABLED)

    def _list_harness_tools(self) -> None:
        self._harness_append("Available harness tools:")
        for name, tool in sorted(TOOLS.items()):
            self._harness_append(f"  {name}: {tool.description}")
        self._harness_append(
            "Safety: destructive commands (del, rm, format, shutdown, etc.) "
            "are denied. File access limited to home dir + cwd."
        )

    def _run_harness(self) -> None:
        objective = self.harness_obj.get().strip()
        if not objective:
            messagebox.showwarning("Harness", "Enter an objective first.")
            return
        if self.ollama is None:
            messagebox.showerror("Harness", "Ollama client not available.")
            return
        model = self.model_var.get().strip()
        if not model:
            try:
                tags = self.ollama.tags()
            except OllamaError as exc:
                messagebox.showerror("Harness", f"Cannot reach Ollama: {exc}")
                return
            if not tags:
                messagebox.showwarning("Harness", "No Ollama models found. Run: ollama pull <model>")
                return
            default = pick_chat_model(tags)
            if default is None:
                messagebox.showwarning("Harness", "No chat-capable Ollama models found.")
                return
            model = default.name

        num_ctx = int(self.harness_ctx_var.get() or "4096")
        self.harness_run_btn.configure(state=tk.DISABLED)
        self._harness_append(f"[harness] Task: {objective}")
        self._harness_append(f"[harness] Model: {model}  num_ctx: {num_ctx}")
        self._harness_append(f"[harness] Tools: {', '.join(sorted(TOOLS))}")
        self._harness_append("-" * 50)
        self.harness_obj.set("")
        self.status_var.set("Harness running…")

        def _run() -> None:
            try:
                store = open_store()
                try:
                    h = Harness(store, self.ollama, model=model, num_ctx=num_ctx)
                    task_result = h.run(objective)
                    self.after(0, lambda: self._harness_done(task_result))
                finally:
                    store.close()
            except Exception as exc:  # noqa: BLE001
                self.after(0, lambda: self._harness_error(str(exc)))

        threading.Thread(target=_run, daemon=True).start()

    def _harness_done(self, task_result: HarnessTask) -> None:
        self.harness_run_btn.configure(state=tk.NORMAL)
        self._harness_append("-" * 50)
        self._harness_append("FINAL ANSWER:")
        self._harness_append(task_result.result or "(no result)")
        self._harness_append("=" * 50)
        self._refresh_conversations()
        self.status_var.set("Harness complete")

    def _harness_error(self, err: str) -> None:
        self.harness_run_btn.configure(state=tk.NORMAL)
        self._harness_append(f"[harness] ERROR: {err}")
        self.status_var.set("Harness failed")
        messagebox.showerror("Harness error", err)

    def _ollama_status(self) -> None:
        try:
            tags = self.ollama.tags() if self.ollama else []
        except OllamaError as exc:
            messagebox.showerror("Ollama", f"Cannot reach Ollama: {exc}")
            return
        if not tags:
            messagebox.showinfo("Ollama", "Ollama is reachable but no models are pulled.\nRun: ollama pull <model>")
            return
        lines = "\n".join(f"• {t.name} ({t.size_gb} GB)" for t in tags)
        messagebox.showinfo("Ollama models", f"{len(tags)} model(s):\n{lines}")

    def _show_hardware(self) -> None:
        def _run() -> None:
            try:
                result = diagnose(detect_machine())
            except Exception as exc:
                self.after(0, lambda: messagebox.showerror("Hardware", str(exc)))
                return
            self.after(0, lambda: self._hardware_dialog(result))

        threading.Thread(target=_run, daemon=True).start()

    def _hardware_dialog(self, result: dict) -> None:
        dlg = tk.Toplevel(self)
        dlg.title("Hardware diagnostics")
        dlg.transient(self)
        dlg.grab_set()
        text = tk.Text(dlg, wrap=tk.WORD, width=70, height=24, padx=8, pady=8)
        text.pack(fill=tk.BOTH, expand=True)
        text.insert(tk.END, json.dumps(result, indent=2))
        text.configure(state=tk.DISABLED)
        ttk.Button(dlg, text="Close", command=dlg.destroy).pack(pady=6)

    # ── helpers ───────────────────────────────────────────────────

    @staticmethod
    def _ts(ts: float) -> str:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))

    def _on_close(self) -> None:
        try:
            self.store.close()
        finally:
            self.destroy()


def main() -> None:
    app = LocalPalaceApp()
    app.mainloop()


if __name__ == "__main__":
    main()
