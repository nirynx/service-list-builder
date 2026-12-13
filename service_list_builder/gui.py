from __future__ import annotations

import ctypes
import os
import subprocess
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

from catalog import (
    BLOAT_AUTOLOGGERS,
    BLOAT_IFEO_EXECUTABLES,
    BLOAT_SCHEDULED_TASKS,
    MINIMAL_CORE_WHITELIST,
)
from consts import SERVICE_TYPE_NAMES, START_TYPE_NAMES, VERSION
from engine import (
    BuildPlan,
    auto_resolve_dependencies,
    build_plan_from_ini,
    build_plan_from_ini_text,
    compute_effective_disable_set,
    export_plan_to_ini,
    format_plan_as_ini,
    generate_scripts,
    is_boot_critical,
    run_batch_script,
    validate_dependencies,
)
from snapshot import (
    generate_restore_script_from_snapshot,
    load_baseline_snapshot,
)
from win32_utils import (
    ServiceInfo,
    collect_services_metadata,
    get_dependencies,
    get_running_process_list,
    is_admin,
)

# Minimal Dark Palette
BG_ROOT = "#0e1116"
BG_SURFACE = "#151a22"
BG_ELEVATED = "#1c222d"
BG_BTN = "#222936"
BG_BTN_HOVER = "#2c3545"
BG_INPUT = "#0b0e13"
BG_ACCENT = "#2563eb"
BG_ACCENT_HOVER = "#1d4ed8"
BORDER_SUBTLE = "#262e3b"

FG_PRIMARY = "#eef2f6"
FG_SECONDARY = "#8b95a5"
FG_MUTED = "#64748b"
FG_GREEN = "#34d399"
FG_RED = "#f87171"
FG_BLUE = "#93c5fd"


class ServiceListBuilderGUI:
    def __init__(self, root: tk.Tk, base_dir: str, initial_ini: str | None = None) -> None:
        self.root = root
        self.base_dir = base_dir
        self.services_map: dict[str, ServiceInfo] = {}
        self.process_count: int = 0

        default_ini = initial_ini or os.path.join(base_dir, "lists.ini")
        self.ini_path_var = tk.StringVar(value=default_ini)

        # Settings synced with [settings] in INI
        self.svchost_merge_var = tk.BooleanVar(value=False)
        self.running_only_var = tk.BooleanVar(value=False)
        self.privacy_tweaks_var = tk.BooleanVar(value=False)
        self.expert_unlock_var = tk.BooleanVar(value=False)

        self.search_var = tk.StringVar()
        self.filter_var = tk.StringVar(value="All")
        self.status_line_var = tk.StringVar(value="Scanning services...")
        self.log_visible = False

        self.plan = BuildPlan()
        self.last_build_dir: str | None = None

        self._setup_window()
        self._configure_styles()
        self._build_ui()
        self._load_system_and_ini()

    def _setup_window(self) -> None:
        self._update_title()
        self.root.geometry("980x640")
        self.root.minsize(820, 520)
        self.root.configure(bg=BG_ROOT)

    def _update_title(self) -> None:
        name = os.path.basename(self.ini_path_var.get().strip()) or "lists.ini"
        self.root.title(f"Service List Builder v{VERSION} — {name}")

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", background=BG_SURFACE, foreground=FG_PRIMARY, fieldbackground=BG_INPUT)
        style.configure("TFrame", background=BG_SURFACE)
        style.configure("TLabel", background=BG_SURFACE, foreground=FG_PRIMARY, font=("Segoe UI", 9))

        style.configure(
            "TCombobox",
            fieldbackground=BG_INPUT,
            background=BG_BTN,
            foreground=FG_PRIMARY,
            arrowcolor=FG_SECONDARY,
            bordercolor=BORDER_SUBTLE,
            lightcolor=BORDER_SUBTLE,
            darkcolor=BORDER_SUBTLE,
            padding=4,
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", BG_INPUT)],
            foreground=[("readonly", FG_PRIMARY)],
            selectbackground=[("readonly", BG_INPUT)],
            selectforeground=[("readonly", FG_PRIMARY)],
            background=[("active", BG_BTN_HOVER)],
        )
        self.root.option_add("*TCombobox*Listbox.background", BG_INPUT)
        self.root.option_add("*TCombobox*Listbox.foreground", FG_PRIMARY)
        self.root.option_add("*TCombobox*Listbox.selectBackground", BG_ACCENT)
        self.root.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")

        style.configure("TNotebook", background=BG_ROOT, borderwidth=0)
        style.configure(
            "TNotebook.Tab",
            background=BG_ROOT,
            foreground=FG_SECONDARY,
            padding=(12, 6),
            font=("Segoe UI", 9),
            borderwidth=0,
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", BG_SURFACE)],
            foreground=[("selected", FG_PRIMARY)],
        )

        style.configure(
            "Treeview",
            background=BG_INPUT,
            foreground=FG_PRIMARY,
            fieldbackground=BG_INPUT,
            rowheight=24,
            borderwidth=0,
            font=("Segoe UI", 9),
        )
        style.configure(
            "Treeview.Heading",
            background=BG_ELEVATED,
            foreground=FG_SECONDARY,
            font=("Segoe UI", 8, "bold"),
            relief="flat",
        )
        style.map("Treeview", background=[("selected", "#1e3a5f")], foreground=[("selected", "#ffffff")])

    def _btn(
        self,
        parent: tk.Misc,
        text: str,
        command: object,
        primary: bool = False,
        padx: int = 10,
        pady: int = 4,
    ) -> tk.Button:
        bg = BG_ACCENT if primary else BG_BTN
        hover = BG_ACCENT_HOVER if primary else BG_BTN_HOVER
        return tk.Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg="#ffffff" if primary else FG_PRIMARY,
            activebackground=hover,
            activeforeground="#ffffff",
            relief="flat",
            bd=0,
            highlightthickness=1,
            highlightbackground="#3b82f6" if primary else BORDER_SUBTLE,
            padx=padx,
            pady=pady,
            cursor="hand2",
            font=("Segoe UI", 9, "bold" if primary else "normal"),
        )

    def _chk(self, parent: tk.Misc, text: str, var: tk.BooleanVar, command: object) -> tk.Checkbutton:
        return tk.Checkbutton(
            parent,
            text=text,
            variable=var,
            command=command,
            bg=BG_ELEVATED,
            fg=FG_PRIMARY,
            selectcolor=BG_INPUT,
            activebackground=BG_ELEVATED,
            activeforeground=FG_PRIMARY,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
            font=("Segoe UI", 9),
        )

    # -----------------------------------------------------------------------
    # UI Construction
    # -----------------------------------------------------------------------

    def _build_ui(self) -> None:
        # 1. Clean Header Bar
        hdr = tk.Frame(self.root, bg=BG_ROOT, padx=16, pady=10)
        hdr.pack(fill="x")

        title_area = tk.Frame(hdr, bg=BG_ROOT)
        title_area.pack(side="left")
        tk.Label(
            title_area,
            text="Service List Builder",
            bg=BG_ROOT,
            fg=FG_PRIMARY,
            font=("Segoe UI", 13, "bold"),
        ).pack(side="left")
        self.lbl_mode = tk.Label(
            title_area,
            text="Individual Mode",
            bg=BG_ROOT,
            fg=FG_SECONDARY,
            font=("Segoe UI", 9),
            padx=10,
        )
        self.lbl_mode.pack(side="left")

        right_hdr = tk.Frame(hdr, bg=BG_ROOT)
        right_hdr.pack(side="right")

        self.lbl_summary = tk.Label(
            right_hdr,
            text="Processes: --  ·  Disable: 0  ·  Conflicts: 0",
            bg=BG_ROOT,
            fg=FG_SECONDARY,
            font=("Segoe UI", 8),
        )
        self.lbl_summary.pack(side="left", padx=(0, 10))

        self.btn_fix_inline = self._btn(right_hdr, "Fix Conflicts", self._on_auto_fix_deps, padx=8, pady=2)
        self._btn(right_hdr, "Import INI", self._on_browse_ini, padx=9, pady=3).pack(side="left", padx=(0, 4))

        self.btn_more = self._btn(right_hdr, "Menu ▾", self._open_top_menu, padx=9, pady=3)
        self.btn_more.pack(side="left")

        self.top_menu = tk.Menu(
            self.root,
            tearoff=0,
            bg=BG_ELEVATED,
            fg=FG_PRIMARY,
            activebackground=BG_ACCENT,
            activeforeground="#ffffff",
        )
        self.top_menu.add_command(label="Reload INI (F5)", command=self._on_reload_ini)
        self.top_menu.add_command(label="Save INI (Ctrl+S)", command=self._on_save_ini)
        self.top_menu.add_command(label="Save INI As...", command=self._on_save_ini_as)
        self.top_menu.add_separator()
        self.top_menu.add_command(label="Populate Core Whitelist", command=self._on_populate_core_whitelist)
        self.top_menu.add_command(label="Clear Whitelist (Individual Mode)", command=self._on_clear_whitelist)
        self.top_menu.add_command(label="Auto-Fix Dependencies", command=self._on_auto_fix_deps)
        self.top_menu.add_separator()
        self.top_menu.add_command(label="Open Output Folder", command=self._on_open_build_dir)

        # 2. Main Minimal Tab Workspace
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=16, pady=(0, 8))

        self.tab_services = tk.Frame(self.notebook, bg=BG_SURFACE, padx=12, pady=10)
        self.tab_advanced = tk.Frame(self.notebook, bg=BG_SURFACE, padx=12, pady=10)
        self.tab_raw = tk.Frame(self.notebook, bg=BG_SURFACE, padx=12, pady=10)

        self.notebook.add(self.tab_services, text="Services")
        self.notebook.add(self.tab_advanced, text="Advanced & Extras")
        self.notebook.add(self.tab_raw, text="Raw INI")

        self._build_services_tab()
        self._build_advanced_tab()
        self._build_raw_ini_tab()

        # 3. Collapsible Log Drawer (hidden by default for clean UI)
        self.log_drawer = tk.Frame(self.root, bg=BG_ROOT, padx=16, pady=0)
        self.status_box = scrolledtext.ScrolledText(
            self.log_drawer,
            height=5,
            bg=BG_INPUT,
            fg=FG_SECONDARY,
            font=("Consolas", 8),
            relief="flat",
            wrap="word",
            highlightthickness=1,
            highlightbackground=BORDER_SUBTLE,
        )
        self.status_box.pack(fill="x", pady=(0, 6))

        # 4. Focused Footer Bar
        footer = tk.Frame(self.root, bg=BG_ROOT, padx=16, pady=10)
        footer.pack(fill="x")

        status_left = tk.Frame(footer, bg=BG_ROOT)
        status_left.pack(side="left", fill="x", expand=True)

        self.btn_log_toggle = self._btn(status_left, "Log ▴", self._toggle_log_drawer, padx=7, pady=3)
        self.btn_log_toggle.pack(side="left", padx=(0, 8))

        tk.Label(
            status_left,
            textvariable=self.status_line_var,
            bg=BG_ROOT,
            fg=FG_SECONDARY,
            font=("Segoe UI", 8),
            anchor="w",
        ).pack(side="left", fill="x", expand=True)

        actions_right = tk.Frame(footer, bg=BG_ROOT)
        actions_right.pack(side="right")

        self._btn(actions_right, "Save INI", self._on_save_ini, padx=10, pady=5).pack(side="left", padx=(0, 4))

        self.btn_run_menu = self._btn(actions_right, "Apply / Restore ▾", self._open_apply_menu, padx=10, pady=5)
        self.btn_run_menu.pack(side="left", padx=(0, 6))

        self.apply_menu = tk.Menu(
            self.root,
            tearoff=0,
            bg=BG_ELEVATED,
            fg=FG_PRIMARY,
            activebackground=BG_ACCENT,
            activeforeground="#ffffff",
        )
        self.apply_menu.add_command(label="Run Disable Script Now (TrustedInstaller)", command=self._on_apply_now)
        self.apply_menu.add_command(label="Restore Original Baseline", command=self._on_restore_baseline)
        self.apply_menu.add_separator()
        self.apply_menu.add_command(label="Open Output Folder", command=self._on_open_build_dir)

        self._btn(actions_right, "Generate Scripts", self._on_generate_scripts, primary=True, padx=14, pady=5).pack(side="left")

        # Keyboard shortcuts
        self.root.bind("<Control-s>", lambda _e: self._on_save_ini())
        self.root.bind("<Control-o>", lambda _e: self._on_browse_ini())
        self.root.bind("<Control-f>", lambda _e: self._focus_search())
        self.root.bind("<F5>", lambda _e: self._on_reload_ini())

    def _build_services_tab(self) -> None:
        bar = tk.Frame(self.tab_services, bg=BG_SURFACE)
        bar.pack(fill="x", pady=(0, 8))

        self.search_entry = tk.Entry(
            bar,
            textvariable=self.search_var,
            bg=BG_INPUT,
            fg=FG_PRIMARY,
            insertbackground=FG_PRIMARY,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER_SUBTLE,
            highlightcolor=BG_ACCENT,
            width=28,
            font=("Segoe UI", 9),
        )
        self.search_entry.pack(side="left", padx=(0, 8), ipady=4)
        self.search_var.trace_add("write", lambda *_: self._refresh_tree())

        flt = ttk.Combobox(
            bar,
            textvariable=self.filter_var,
            values=["All", "Will Disable", "Will Keep", "Running Now", "User-Mode", "Kernel Drivers", "3rd-Party"],
            state="readonly",
            width=15,
        )
        flt.pack(side="left", padx=(0, 8))
        flt.bind("<<ComboboxSelected>>", lambda *_: self._refresh_tree())

        self._btn(bar, "Keep", lambda: self._set_selected_action("keep"), padx=9, pady=3).pack(side="left", padx=(0, 4))
        self._btn(bar, "Disable", lambda: self._set_selected_action("disable"), padx=9, pady=3).pack(side="left")

        tk.Label(
            bar,
            text="Double-click or press Space to toggle · Right-click for details",
            bg=BG_SURFACE,
            fg=FG_MUTED,
            font=("Segoe UI", 8),
        ).pack(side="right")

        tree_wrap = tk.Frame(self.tab_services, bg=BG_SURFACE)
        tree_wrap.pack(fill="both", expand=True)

        cols = ("action", "name", "display", "type", "start", "status", "vendor")
        self.tree = ttk.Treeview(tree_wrap, columns=cols, show="headings", selectmode="extended")
        headers = {
            "action": ("Action", 88),
            "name": ("Service", 160),
            "display": ("Display Name", 230),
            "type": ("Type", 125),
            "start": ("Start", 75),
            "status": ("State", 85),
            "vendor": ("Vendor", 145),
        }
        for col, (title, width) in headers.items():
            self.tree.heading(col, text=title, command=lambda c=col: self._sort_tree(c, False))
            self.tree.column(col, width=width, anchor="w")

        vsb = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        self.tree.tag_configure("disable", foreground=FG_RED)
        self.tree.tag_configure("keep", foreground=FG_GREEN)
        self.tree.tag_configure("locked", foreground=FG_BLUE)
        self.tree.tag_configure("untouched", foreground=FG_SECONDARY)
        self.tree.bind("<Double-1>", self._on_tree_double_click)
        self.tree.bind("<space>", self._on_tree_double_click)
        self.tree.bind("<Return>", self._on_tree_double_click)
        self.tree.bind("<Button-3>", self._on_tree_right_click)

        self.ctx_menu = tk.Menu(
            self.root,
            tearoff=0,
            bg=BG_ELEVATED,
            fg=FG_PRIMARY,
            activebackground=BG_ACCENT,
            activeforeground="#ffffff",
        )
        self.ctx_menu.add_command(label="Keep Selected", command=lambda: self._set_selected_action("keep"))
        self.ctx_menu.add_command(label="Disable Selected", command=lambda: self._set_selected_action("disable"))
        self.ctx_menu.add_separator()
        self.ctx_menu.add_command(label="Show Dependencies", command=self._on_show_selected_deps)

    def _build_advanced_tab(self) -> None:
        # Top Card: Settings & Mode Actions
        settings_card = tk.Frame(self.tab_advanced, bg=BG_ELEVATED, padx=12, pady=10)
        settings_card.pack(fill="x", pady=(0, 10))

        row1 = tk.Frame(settings_card, bg=BG_ELEVATED)
        row1.pack(fill="x", pady=(0, 6))
        tk.Label(row1, text="INI Settings", bg=BG_ELEVATED, fg=FG_PRIMARY, font=("Segoe UI", 9, "bold")).pack(side="left")

        self._btn(row1, "Clear Whitelist", self._on_clear_whitelist, padx=8, pady=2).pack(side="right", padx=(4, 0))
        self._btn(row1, "Load Core Whitelist", self._on_populate_core_whitelist, padx=8, pady=2).pack(side="right")

        row2 = tk.Frame(settings_card, bg=BG_ELEVATED)
        row2.pack(fill="x")
        self._chk(row2, "Merge svchost.exe", self.svchost_merge_var, self._sync_settings_from_ui).pack(side="left", padx=(0, 12))
        self._chk(row2, "Only Disable Running", self.running_only_var, self._sync_settings_from_ui).pack(side="left", padx=(0, 12))
        self._chk(row2, "Privacy & Background Tweaks", self.privacy_tweaks_var, self._sync_settings_from_ui).pack(side="left", padx=(0, 12))
        self._chk(row2, "Expert Unlock (Boot-Critical)", self.expert_unlock_var, self._on_expert_unlock).pack(side="left")

        # INI Path Display
        path_row = tk.Frame(settings_card, bg=BG_ELEVATED)
        path_row.pack(fill="x", pady=(8, 0))
        tk.Label(path_row, text="Active INI:", bg=BG_ELEVATED, fg=FG_SECONDARY, font=("Segoe UI", 8)).pack(side="left")
        tk.Entry(
            path_row,
            textvariable=self.ini_path_var,
            bg=BG_INPUT,
            fg=FG_SECONDARY,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER_SUBTLE,
            font=("Segoe UI", 8),
            state="readonly",
            readonlybackground=BG_INPUT,
        ).pack(side="left", fill="x", expand=True, padx=6, ipady=2)

        # Bottom Grid: 4 Aggressive INI Lists
        grid = tk.Frame(self.tab_advanced, bg=BG_SURFACE)
        grid.pack(fill="both", expand=True)
        grid.grid_columnconfigure(0, weight=1)
        grid.grid_columnconfigure(1, weight=1)
        grid.grid_rowconfigure(0, weight=1)
        grid.grid_rowconfigure(1, weight=1)

        self.txt_renames = self._make_section_box(grid, 0, 0, "[rename_binaries]")
        self.txt_ifeo = self._make_section_box(grid, 0, 1, "[ifeo_block]", quick_items=sorted(BLOAT_IFEO_EXECUTABLES))
        self.txt_tasks = self._make_section_box(grid, 1, 0, "[disabled_tasks]", quick_items=sorted(BLOAT_SCHEDULED_TASKS))
        self.txt_loggers = self._make_section_box(grid, 1, 1, "[disabled_autologgers]", quick_items=sorted(BLOAT_AUTOLOGGERS))

    def _make_section_box(
        self,
        parent: tk.Misc,
        row: int,
        col: int,
        title: str,
        quick_items: list[str] | None = None,
    ) -> scrolledtext.ScrolledText:
        frame = tk.Frame(parent, bg=BG_ELEVATED, padx=8, pady=8)
        frame.grid(row=row, column=col, sticky="nsew", padx=4, pady=4)

        top = tk.Frame(frame, bg=BG_ELEVATED)
        top.pack(fill="x", pady=(0, 4))
        tk.Label(top, text=title, bg=BG_ELEVATED, fg=FG_PRIMARY, font=("Segoe UI", 9, "bold")).pack(side="left")

        txt = scrolledtext.ScrolledText(
            frame,
            bg=BG_INPUT,
            fg=FG_PRIMARY,
            insertbackground=FG_PRIMARY,
            font=("Consolas", 8),
            relief="flat",
            height=6,
        )
        txt.pack(fill="both", expand=True)
        txt.bind("<FocusOut>", lambda _e: self._sync_extras_from_ui())

        if quick_items is not None:
            def _fill_common() -> None:
                existing = {line.strip() for line in txt.get("1.0", "end").splitlines() if line.strip()}
                merged = sorted(existing | set(quick_items), key=str.lower)
                txt.delete("1.0", "end")
                txt.insert("1.0", "\n".join(merged) + ("\n" if merged else ""))
                self._sync_extras_from_ui()

            self._btn(top, "+ Add Common", _fill_common, padx=7, pady=2).pack(side="right")

        return txt

    def _build_raw_ini_tab(self) -> None:
        bar = tk.Frame(self.tab_raw, bg=BG_SURFACE)
        bar.pack(fill="x", pady=(0, 8))
        tk.Label(bar, text="Edit raw INI text directly, then apply changes to the UI.", bg=BG_SURFACE, fg=FG_SECONDARY, font=("Segoe UI", 8)).pack(side="left")
        self._btn(bar, "Apply to UI", self._on_apply_raw_ini, primary=True, padx=10, pady=3).pack(side="right", padx=(4, 0))
        self._btn(bar, "Refresh", self._sync_raw_ini_box, padx=10, pady=3).pack(side="right")

        self.txt_raw_ini = scrolledtext.ScrolledText(
            self.tab_raw,
            bg=BG_INPUT,
            fg=FG_PRIMARY,
            insertbackground=FG_PRIMARY,
            font=("Consolas", 9),
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER_SUBTLE,
        )
        self.txt_raw_ini.pack(fill="both", expand=True)

    # -----------------------------------------------------------------------
    # Menu & Drawer Helpers
    # -----------------------------------------------------------------------

    def _open_top_menu(self) -> None:
        x = self.btn_more.winfo_rootx()
        y = self.btn_more.winfo_rooty() + self.btn_more.winfo_height()
        self.top_menu.tk_popup(x, y)

    def _open_apply_menu(self) -> None:
        x = self.btn_run_menu.winfo_rootx()
        y = self.btn_run_menu.winfo_rooty() + self.btn_run_menu.winfo_height()
        self.apply_menu.tk_popup(x, y)

    def _toggle_log_drawer(self) -> None:
        if self.log_visible:
            self.log_drawer.pack_forget()
            self.btn_log_toggle.config(text="Log ▴")
            self.log_visible = False
        else:
            # Pack just above footer
            children = self.root.pack_slaves()
            footer = children[-1]
            self.log_drawer.pack(fill="x", before=footer)
            self.btn_log_toggle.config(text="Log ▾")
            self.log_visible = True

    # -----------------------------------------------------------------------
    # Sync & Loading Logic
    # -----------------------------------------------------------------------

    def _log(self, msg: str) -> None:
        self.status_box.insert("end", msg + "\n")
        self.status_box.see("end")
        self.status_line_var.set(msg)

    def _load_system_and_ini(self) -> None:
        self.status_line_var.set("Scanning installed Windows services...")

        def _worker() -> None:
            svcs = collect_services_metadata(include_company=True)
            procs = get_running_process_list()

            def _done() -> None:
                self.services_map = svcs
                self.process_count = len(procs)
                ini_file = self.ini_path_var.get()
                if os.path.isfile(ini_file):
                    self._load_ini_file(ini_file)
                else:
                    self._log(f"Ready — {os.path.basename(ini_file)} not found yet; starting with empty config.")
                    self._refresh_all_views()

            self.root.after(0, _done)

        threading.Thread(target=_worker, daemon=True).start()

    def _load_ini_file(self, path: str) -> None:
        self.plan = build_plan_from_ini(path, self.services_map)
        self.ini_path_var.set(path)
        self._update_title()
        self._apply_plan_to_ui()
        self._log(f"Loaded {os.path.basename(path)}")

    def _apply_plan_to_ui(self) -> None:
        self.svchost_merge_var.set(self.plan.svchost_merge)
        self.running_only_var.set(self.plan.disable_running_only)
        self.privacy_tweaks_var.set(self.plan.apply_privacy_tweaks)
        self.expert_unlock_var.set(self.plan.expert_unlock)

        self._set_text(self.txt_renames, sorted(self.plan.rename_binaries, key=str.lower))
        self._set_text(self.txt_ifeo, sorted(self.plan.ifeo_block_exes, key=str.lower))
        self._set_text(self.txt_tasks, sorted(self.plan.disabled_tasks))
        self._set_text(self.txt_loggers, sorted(self.plan.disabled_autologgers, key=str.lower))
        self._refresh_all_views()

    def _set_text(self, widget: scrolledtext.ScrolledText, lines: list[str]) -> None:
        widget.delete("1.0", "end")
        if lines:
            widget.insert("1.0", "\n".join(lines) + "\n")

    def _get_lines(self, widget: scrolledtext.ScrolledText) -> set[str]:
        return {
            line.strip()
            for line in widget.get("1.0", "end").splitlines()
            if line.strip() and not line.strip().startswith(("#", ";"))
        }

    def _sync_settings_from_ui(self) -> None:
        self.plan.svchost_merge = self.svchost_merge_var.get()
        self.plan.disable_running_only = self.running_only_var.get()
        self.plan.apply_privacy_tweaks = self.privacy_tweaks_var.get()
        self.plan.expert_unlock = self.expert_unlock_var.get()
        self._refresh_all_views()

    def _sync_extras_from_ui(self) -> None:
        self.plan.rename_binaries = self._get_lines(self.txt_renames)
        self.plan.ifeo_block_exes = self._get_lines(self.txt_ifeo)
        self.plan.disabled_tasks = self._get_lines(self.txt_tasks)
        self.plan.disabled_autologgers = self._get_lines(self.txt_loggers)
        self._sync_raw_ini_box()

    def _sync_raw_ini_box(self) -> None:
        self.txt_raw_ini.delete("1.0", "end")
        self.txt_raw_ini.insert("1.0", format_plan_as_ini(self.plan, self.services_map))

    def _refresh_all_views(self) -> None:
        if not self.services_map:
            return
        disabled_set = compute_effective_disable_set(self.plan, self.services_map)

        if self.plan.is_whitelist_mode:
            self.lbl_mode.config(text=f"Whitelist Mode ({len(self.plan.enabled_services)} kept)")
        else:
            self.lbl_mode.config(text=f"Individual Mode ({len(self.plan.disabled_services)} selected)")

        report = validate_dependencies(self.plan, self.services_map)
        conflicts = len(report.missing_enabled_deps) + len(report.required_by_active) if report.has_errors else 0

        self.lbl_summary.config(
            text=f"Processes: {self.process_count}  ·  Disable: {len(disabled_set)}  ·  Conflicts: {conflicts}",
            fg=FG_RED if conflicts > 0 else FG_SECONDARY,
        )
        if conflicts > 0:
            if not self.btn_fix_inline.winfo_ismapped():
                self.btn_fix_inline.pack(side="left", padx=(0, 6))
        elif self.btn_fix_inline.winfo_ismapped():
            self.btn_fix_inline.pack_forget()

        self._refresh_tree(disabled_lower={s.lower() for s in disabled_set})
        self._sync_raw_ini_box()

    def _refresh_tree(self, disabled_lower: set[str] | None = None) -> None:
        if disabled_lower is None:
            disabled_lower = {s.lower() for s in compute_effective_disable_set(self.plan, self.services_map)}

        self.tree.delete(*self.tree.get_children())
        query = self.search_var.get().strip().lower()
        flt = self.filter_var.get()

        for lower, info in sorted(self.services_map.items(), key=lambda kv: kv[1].name.lower()):
            locked = is_boot_critical(info.name) and not self.plan.expert_unlock
            is_dis = lower in disabled_lower

            if locked:
                action, tag = "Locked", "locked"
            elif is_dis:
                action, tag = "Disable", "disable"
            elif self.plan.is_whitelist_mode and info.is_user_mode:
                action, tag = "Keep", "keep"
            else:
                action, tag = "—", "untouched"

            if flt == "Will Disable" and not is_dis:
                continue
            if flt == "Will Keep" and (is_dis or not info.is_user_mode):
                continue
            if flt == "Running Now" and not info.running:
                continue
            if flt == "User-Mode" and not info.is_user_mode:
                continue
            if flt == "Kernel Drivers" and info.is_user_mode:
                continue
            if flt == "3rd-Party" and info.is_microsoft is not False:
                continue

            vendor = info.company_name or ("Microsoft" if info.is_microsoft else "Unknown")
            if query and query not in f"{info.name} {info.display_name} {vendor}".lower():
                continue

            self.tree.insert(
                "",
                "end",
                iid=info.name,
                values=(
                    action,
                    info.name,
                    info.display_name,
                    SERVICE_TYPE_NAMES.get(info.service_type, f"0x{info.service_type:X}"),
                    START_TYPE_NAMES.get(info.start_type, "N/A") if info.start_type is not None else "N/A",
                    f"Running ({info.pid})" if info.running else "Stopped",
                    vendor,
                ),
                tags=(tag,),
            )

    def _sort_tree(self, col: str, reverse: bool) -> None:
        items = [(self.tree.set(k, col).lower(), k) for k in self.tree.get_children("")]
        items.sort(reverse=reverse)
        for idx, (_, k) in enumerate(items):
            self.tree.move(k, "", idx)
        self.tree.heading(col, command=lambda: self._sort_tree(col, not reverse))

    # -----------------------------------------------------------------------
    # User Actions
    # -----------------------------------------------------------------------

    def _on_expert_unlock(self) -> None:
        if self.expert_unlock_var.get():
            if not messagebox.askyesno(
                "Expert Unlock",
                "Disabling boot-critical services/drivers can prevent Windows from booting.\nEnable Expert Unlock?",
            ):
                self.expert_unlock_var.set(False)
                return
        self._sync_settings_from_ui()

    def _focus_search(self) -> None:
        self.notebook.select(self.tab_services)
        self.search_entry.focus_set()
        self.search_entry.select_range(0, "end")

    def _on_tree_right_click(self, event: tk.Event) -> None:
        row_id = self.tree.identify_row(event.y)
        if row_id:
            if row_id not in self.tree.selection():
                self.tree.selection_set(row_id)
            self.ctx_menu.tk_popup(event.x_root, event.y_root)

    def _on_show_selected_deps(self) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        svc = sel[0]
        deps = sorted(get_dependencies(svc, kernel_mode=True, services_map=self.services_map), key=str.lower)
        rev = sorted(
            [
                info.name
                for info in self.services_map.values()
                if any(d.lower() == svc.lower() for d in info.dependencies)
            ],
            key=str.lower,
        )
        messagebox.showinfo(
            f"Dependencies: {svc}",
            f"Depends on ({len(deps)}):\n  {', '.join(deps) or 'None'}\n\n"
            f"Required by ({len(rev)}):\n  {', '.join(rev) or 'None'}",
        )

    def _on_tree_double_click(self, _event: tk.Event) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        disabled_lower = {s.lower() for s in compute_effective_disable_set(self.plan, self.services_map)}
        if sel[0].lower() in disabled_lower:
            self._set_selected_action("keep")
        else:
            self._set_selected_action("disable")

    def _set_selected_action(self, action: str) -> None:
        sel = list(self.tree.selection())
        if not sel:
            return
        for svc in sel:
            info = self.services_map.get(svc.lower())
            if not info:
                continue
            if action == "disable":
                if is_boot_critical(svc) and not self.plan.expert_unlock:
                    messagebox.showwarning("Locked", f"'{svc}' is boot-critical. Enable Expert Unlock in Advanced & Extras to modify it.")
                    continue
                if self.plan.is_whitelist_mode and info.is_user_mode:
                    self.plan.enabled_services = {s for s in self.plan.enabled_services if s.lower() != svc.lower()}
                else:
                    self.plan.disabled_services.add(info.name)
            elif action == "keep":
                self.plan.disabled_services = {s for s in self.plan.disabled_services if s.lower() != svc.lower()}
                if self.plan.is_whitelist_mode and info.is_user_mode:
                    self.plan.enabled_services.add(info.name)
        self._refresh_all_views()

    def _on_populate_core_whitelist(self) -> None:
        present = {k: v.name for k, v in self.services_map.items()}
        for svc in MINIMAL_CORE_WHITELIST:
            actual = present.get(svc.lower())
            if actual:
                self.plan.enabled_services.add(actual)
        auto_resolve_dependencies(self.plan, self.services_map)
        self._refresh_all_views()
        self._log("Populated [enabled_services] with minimal core Windows services.")

    def _on_clear_whitelist(self) -> None:
        self.plan.enabled_services.clear()
        self._refresh_all_views()
        self._log("Cleared [enabled_services] (Individual Mode).")

    def _on_browse_ini(self) -> None:
        path = filedialog.askopenfilename(title="Import INI Config", filetypes=[("INI Files", "*.ini"), ("All Files", "*.*")])
        if path:
            self._load_ini_file(path)

    def _on_reload_ini(self) -> None:
        path = self.ini_path_var.get().strip()
        if os.path.isfile(path):
            self._load_ini_file(path)
        else:
            messagebox.showwarning("Not Found", f"File not found: {path}")

    def _on_save_ini(self) -> None:
        self._sync_extras_from_ui()
        path = self.ini_path_var.get().strip()
        if not path:
            self._on_save_ini_as()
            return
        export_plan_to_ini(self.plan, path, services_map=self.services_map)
        self._log(f"Saved {os.path.basename(path)}")

    def _on_save_ini_as(self) -> None:
        self._sync_extras_from_ui()
        path = filedialog.asksaveasfilename(title="Save INI Config", defaultextension=".ini", filetypes=[("INI Files", "*.ini")], initialfile="lists.ini")
        if path:
            self.ini_path_var.set(path)
            self._update_title()
            export_plan_to_ini(self.plan, path, services_map=self.services_map)
            self._log(f"Saved {os.path.basename(path)}")

    def _on_apply_raw_ini(self) -> None:
        try:
            self.plan = build_plan_from_ini_text(self.txt_raw_ini.get("1.0", "end"), self.services_map)
            self._apply_plan_to_ui()
            self._log("Applied raw INI text to UI.")
        except Exception as exc:
            messagebox.showerror("Invalid INI", f"Could not parse INI text:\n{exc}")

    def _on_auto_fix_deps(self) -> None:
        changes = auto_resolve_dependencies(self.plan, self.services_map)
        if changes:
            for ch in changes:
                self._log(f"[Auto-Fix] {ch}")
        else:
            self._log("No dependency conflicts.")
        self._refresh_all_views()

    def _on_generate_scripts(self) -> str | None:
        self._sync_extras_from_ui()
        report = validate_dependencies(self.plan, self.services_map)
        if report.has_errors:
            if messagebox.askyesno("Dependency Conflicts", "Active services depend on items marked for disabling.\n\nAuto-fix dependencies now?"):
                self._on_auto_fix_deps()
                if validate_dependencies(self.plan, self.services_map).has_errors:
                    return None
            else:
                return None

        res = generate_scripts(self.plan, self.services_map, self.base_dir)
        self.last_build_dir = res.build_dir
        self._log(
            f"Built scripts in {res.build_dir} (Services: {res.services_disabled_count}, "
            f"Drivers: {res.drivers_disabled_count}, Tasks: {res.tasks_disabled_count}, "
            f"Autologgers: {res.autologgers_disabled_count}, IFEO: {res.ifeo_blocked_count}, "
            f"Renames: {res.renamed_binaries_count})"
        )
        return res.build_dir

    def _on_apply_now(self) -> None:
        if not is_admin():
            messagebox.showerror("Administrator Required", "Launch via Launch-ServiceListBuilder.bat (as Administrator) to run scripts directly.")
            return
        build_dir = self._on_generate_scripts()
        if not build_dir:
            return
        if not messagebox.askyesno("Run Disable Script", "Apply Services-Disable.bat now with TrustedInstaller privileges?\n(Your original baseline is backed up automatically.)"):
            return

        script_path = os.path.join(build_dir, "Services-Disable.bat")
        self._log("Running Services-Disable.bat...")

        def _worker() -> None:
            code, out = run_batch_script(script_path, self.base_dir)

            def _done() -> None:
                if out:
                    self._log(out)
                self._log(f"Finished (exit code {code}).")
                self._load_system_and_ini()
                if messagebox.askyesno("Reboot Windows", "Applied! Reboot Windows now?"):
                    subprocess.Popen(["shutdown", "/r", "/f", "/t", "0"], creationflags=subprocess.CREATE_NO_WINDOW)

            self.root.after(0, _done)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_restore_baseline(self) -> None:
        baseline = load_baseline_snapshot(self.base_dir)
        if not baseline:
            messagebox.showinfo("No Baseline", "No baseline snapshot saved yet.")
            return
        if not is_admin():
            messagebox.showerror("Administrator Required", "Run as Administrator to restore baseline directly.")
            return
        if not messagebox.askyesno("Restore Baseline", f"Restore all services/settings from baseline ({baseline.created_at})?"):
            return

        restore_dir = os.path.join(self.base_dir, "build", "restore-latest")
        os.makedirs(restore_dir, exist_ok=True)
        script_path = os.path.join(restore_dir, "Services-Restore-Baseline.bat")
        with open(script_path, "w", encoding="utf-8", newline="\r\n") as fh:
            fh.write(generate_restore_script_from_snapshot(baseline, self.services_map, only_changed=True) + "\n")

        def _worker() -> None:
            code, out = run_batch_script(script_path, self.base_dir)

            def _done() -> None:
                if out:
                    self._log(out)
                self._log(f"Baseline restored (exit code {code}).")
                self._load_system_and_ini()
                if messagebox.askyesno("Reboot Windows", "Baseline restored! Reboot Windows now?"):
                    subprocess.Popen(["shutdown", "/r", "/f", "/t", "0"], creationflags=subprocess.CREATE_NO_WINDOW)

            self.root.after(0, _done)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_open_build_dir(self) -> None:
        target = self.last_build_dir or os.path.join(self.base_dir, "build")
        os.makedirs(target, exist_ok=True)
        os.startfile(target)


def launch_gui(base_dir: str, initial_ini: str | None = None) -> int:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    ServiceListBuilderGUI(root, base_dir, initial_ini=initial_ini)
    root.mainloop()
    return 0
