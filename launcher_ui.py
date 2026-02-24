from __future__ import annotations

import ctypes
import ctypes.wintypes
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable

from config_utils import load_config
from input_controller import InputController, create_input_controller
from window_utils import WindowInfo, focus_window, get_foreground_window_info, get_window_info, list_visible_windows

try:
    from PIL import Image as _PILImage, ImageDraw as _PILImageDraw, ImageGrab as _PILImageGrab, ImageTk as _ImageTk  # noqa: F401
    _PIL_AVAILABLE = True
except ImportError:
    _PILImageDraw = None
    _PILImageGrab = None
    _PIL_AVAILABLE = False

CATEGORIES: list[str] = ["metin", "boss", "mob", "item"]
COMBAT_FILTER_CATEGORIES: list[str] = ["metin", "boss", "mob"]
ITEM_CATEGORY = "item"
AUTO_SKILL_KEYS: list[str] = ["1", "2", "3", "4", "f1", "f2", "f3", "f4"]
CATEGORY_LABELS: dict[str, str] = {
    "metin": "Metiny",
    "boss": "Bossy",
    "mob": "Moby",
    "item": "Itemy",
}

# ---- Windows global hotkey (ctypes, no extra packages) ----
_WM_HOTKEY = 0x0312
_MOD_NOREPEAT = 0x4000
_SM_XVIRTUALSCREEN = 76
_SM_YVIRTUALSCREEN = 77
_SM_CXVIRTUALSCREEN = 78
_SM_CYVIRTUALSCREEN = 79


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.wintypes.HWND),
        ("message", ctypes.c_uint),
        ("wParam", ctypes.wintypes.WPARAM),
        ("lParam", ctypes.wintypes.LPARAM),
        ("time", ctypes.c_uint),
        ("pt", ctypes.wintypes.POINT),
    ]


_VK_MAP: dict[str, tuple[str, int]] = {
    "F1": ("F1", 0x70), "F2": ("F2", 0x71), "F3": ("F3", 0x72), "F4": ("F4", 0x73),
    "F5": ("F5", 0x74), "F6": ("F6", 0x75), "F7": ("F7", 0x76), "F8": ("F8", 0x77),
    "F9": ("F9", 0x78), "F10": ("F10", 0x79), "F11": ("F11", 0x7A), "F12": ("F12", 0x7B),
    "Insert": ("Insert", 0x2D), "Delete": ("Delete", 0x2E),
    "Home": ("Home", 0x24), "End": ("End", 0x23),
    "Prior": ("Page Up", 0x21), "Next": ("Page Down", 0x22),
    "Pause": ("Pause", 0x13), "Scroll_Lock": ("Scroll Lock", 0x91),
    "KP_0": ("Num 0", 0x60), "KP_1": ("Num 1", 0x61), "KP_2": ("Num 2", 0x62),
    "KP_3": ("Num 3", 0x63), "KP_4": ("Num 4", 0x64), "KP_5": ("Num 5", 0x65),
    "KP_6": ("Num 6", 0x66), "KP_7": ("Num 7", 0x67), "KP_8": ("Num 8", 0x68),
    "KP_9": ("Num 9", 0x69),
    "KP_Multiply": ("Num *", 0x6A), "KP_Add": ("Num +", 0x6B),
    "KP_Subtract": ("Num -", 0x6D), "KP_Decimal": ("Num .", 0x6E),
    "KP_Divide": ("Num /", 0x6F),
}


class RegionPicker(tk.Toplevel):
    def __init__(
        self,
        parent: tk.Tk,
        *,
        on_select: Callable[[int, int, int, int], None],
        on_close: Callable[[], None],
        label_text: str = "Przeciągnij, aby zaznaczyć region. ESC Anuluje.",
        enable_magnifier: bool = False,
        magnifier_zoom: int = 6,
        magnifier_size: int = 260,
        overlay_alpha: float | None = None,
        allow_click_point: bool = False,
    ) -> None:
        super().__init__(parent)
        self._on_select = on_select
        self._on_close = on_close
        self._allow_click_point = bool(allow_click_point)
        self.start_x_root: int | None = None
        self.start_y_root: int | None = None
        self.rect_id: int | None = None
        self._enable_magnifier = bool(enable_magnifier and _PIL_AVAILABLE and _PILImageGrab is not None)
        self._magnifier_zoom = max(2, int(magnifier_zoom))
        self._magnifier_size = max(120, int(magnifier_size))
        self._magnifier_photo: Any = None
        self._magnifier_window_id: int | None = None
        self._magnifier_label: tk.Label | None = None
        self._screen_img: Any = None
        self._virtual_left = 0
        self._virtual_top = 0
        if self._enable_magnifier:
            try:
                self._virtual_left = int(ctypes.windll.user32.GetSystemMetrics(_SM_XVIRTUALSCREEN))
                self._virtual_top = int(ctypes.windll.user32.GetSystemMetrics(_SM_YVIRTUALSCREEN))
                _ = int(ctypes.windll.user32.GetSystemMetrics(_SM_CXVIRTUALSCREEN))
                _ = int(ctypes.windll.user32.GetSystemMetrics(_SM_CYVIRTUALSCREEN))
                self._screen_img = _PILImageGrab.grab(all_screens=True)
            except Exception:
                self._screen_img = None
                self._enable_magnifier = False

        self.attributes("-fullscreen", True)
        self.attributes("-topmost", True)
        if overlay_alpha is None:
            overlay_alpha = 0.38 if self._enable_magnifier else 0.28
        overlay_alpha = max(0.15, min(0.90, float(overlay_alpha)))
        self.attributes("-alpha", overlay_alpha)
        self.overrideredirect(True)

        self.canvas = tk.Canvas(self, bg="#050607", highlightthickness=0, cursor="crosshair")
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<Motion>", self._on_motion)
        self.bind("<Escape>", self._handle_cancel)

        label = tk.Label(
            self.canvas,
            text=label_text,
            background="#20232a",
            foreground="#f8fafc",
            font=("Segoe UI", 10),
            anchor="w",
            padx=8,
            pady=4,
        )
        self.canvas.create_window(8, 8, anchor="nw", window=label)
        if self._enable_magnifier:
            self._magnifier_label = tk.Label(
                self.canvas,
                text="ZOOM",
                background="#111111",
                foreground="#f8fafc",
                font=("Consolas", 9),
                borderwidth=1,
                relief=tk.SOLID,
                compound=tk.TOP,
                padx=4,
                pady=4,
            )
            self._magnifier_window_id = self.canvas.create_window(16, 56, anchor="nw", window=self._magnifier_label)
        self.focus_force()

    def _on_press(self, event: tk.Event) -> None:
        self.start_x_root = event.x_root
        self.start_y_root = event.y_root
        self._clear_rectangle()
        self._update_magnifier(event.x_root, event.y_root)

    def _on_motion(self, event: tk.Event) -> None:
        self._update_magnifier(event.x_root, event.y_root)

    def _on_drag(self, event: tk.Event) -> None:
        if self.start_x_root is None or self.start_y_root is None:
            return
        x = event.x_root - self.winfo_rootx()
        y = event.y_root - self.winfo_rooty()
        self._clear_rectangle()
        self.rect_id = self.canvas.create_rectangle(
            self.start_x_root - self.winfo_rootx(),
            self.start_y_root - self.winfo_rooty(),
            x,
            y,
            outline="#38bdf8",
            fill="#38bdf8",
            stipple="gray25",
            width=3,
        )
        self._update_magnifier(event.x_root, event.y_root)

    def _on_release(self, event: tk.Event) -> None:
        if self.start_x_root is None or self.start_y_root is None:
            return
        end_x = event.x_root
        end_y = event.y_root
        width = abs(end_x - self.start_x_root)
        height = abs(end_y - self.start_y_root)
        if width < 2 or height < 2:
            if self._allow_click_point:
                self._notify_selection(end_x, end_y, 1, 1)
                self.destroy()
                return
            self._clear_rectangle()
            return
        left = min(self.start_x_root, end_x)
        top = min(self.start_y_root, end_y)
        self._notify_selection(left, top, width, height)
        self.destroy()

    def _handle_cancel(self, _: tk.Event | None = None) -> None:
        self.destroy()

    def _clear_rectangle(self) -> None:
        if self.rect_id is not None:
            self.canvas.delete(self.rect_id)
            self.rect_id = None

    def _update_magnifier(self, x_root: int, y_root: int) -> None:
        if not self._enable_magnifier or self._screen_img is None or self._magnifier_label is None:
            return
        src_w, src_h = self._screen_img.size
        src_half = max(6, int(self._magnifier_size / (2 * self._magnifier_zoom)))
        sx = int(x_root - self._virtual_left)
        sy = int(y_root - self._virtual_top)
        sx = max(src_half, min(src_w - src_half - 1, sx))
        sy = max(src_half, min(src_h - src_half - 1, sy))
        crop = self._screen_img.crop((sx - src_half, sy - src_half, sx + src_half, sy + src_half))
        zoomed = crop.resize((self._magnifier_size, self._magnifier_size), _PILImage.NEAREST)
        if _PILImageDraw is not None:
            draw = _PILImageDraw.Draw(zoomed)
            mid = self._magnifier_size // 2
            draw.line((mid, 0, mid, self._magnifier_size), fill=(255, 70, 70), width=1)
            draw.line((0, mid, self._magnifier_size, mid), fill=(255, 70, 70), width=1)
        self._magnifier_photo = _ImageTk.PhotoImage(zoomed)
        self._magnifier_label.configure(
            image=self._magnifier_photo,
            text=f"ZOOM x{self._magnifier_zoom}  x={x_root} y={y_root}",
        )
        self._position_magnifier(x_root, y_root)

    def _position_magnifier(self, x_root: int, y_root: int) -> None:
        if self._magnifier_window_id is None:
            return
        x_local = int(x_root - self.winfo_rootx() + 22)
        y_local = int(y_root - self.winfo_rooty() + 22)
        max_x = max(0, int(self.winfo_width()) - (self._magnifier_size + 24))
        max_y = max(0, int(self.winfo_height()) - (self._magnifier_size + 46))
        x_local = max(0, min(max_x, x_local))
        y_local = max(0, min(max_y, y_local))
        self.canvas.coords(self._magnifier_window_id, x_local, y_local)

    def _notify_selection(self, left: int, top: int, width: int, height: int) -> None:
        try:
            self._on_select(left, top, width, height)
        except Exception:
            pass

    def destroy(self) -> None:
        if self._on_close is not None:
            callback = self._on_close
            self._on_close = None
            callback()
        super().destroy()


class BotLauncherUI:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Screen Bot Launcher")
        self.root.geometry("980x720")
        self.root.minsize(900, 640)

        self.is_frozen = bool(getattr(sys, "frozen", False))
        if self.is_frozen:
            self.project_dir = Path(sys.executable).resolve().parent
        else:
            self.project_dir = Path(__file__).resolve().parent
        self.bot_exe_path = self.project_dir / "bot.exe"
        self.bot_exe_fallback_path = self.project_dir / "bot_fixed.exe"
        self.simple_bot_exe_path = self.project_dir / "bot_simple.exe"
        self.process: subprocess.Popen[str] | None = None
        self.preview_process: subprocess.Popen[str] | None = None
        self.log_queue: queue.Queue[str] = queue.Queue()
        self.is_closing = False

        self.left_var = tk.StringVar(value="200")
        self.top_var = tk.StringVar(value="150")
        self.width_var = tk.StringVar(value="1000")
        self.height_var = tk.StringVar(value="700")
        self.preview_var = tk.BooleanVar(value=False)
        self.simple_preview_var = tk.BooleanVar(value=False)
        self.show_only_best_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value="Idle")
        self.test_action_var = tk.StringVar(value="space")
        self.test_delay_var = tk.StringVar(value="2.0")
        self.test_interval_var = tk.StringVar(value="0.5")
        self.test_running = False
        self.test_stop_event = threading.Event()
        self.test_thread: threading.Thread | None = None
        self.test_controller: InputController | None = None
        self.input_entries: list[ttk.Entry] = []
        self.window_controls: list[ttk.Widget] = []
        self.region_picker: RegionPicker | None = None
        self.region_summary_var = tk.StringVar(value="Region not set")
        self.minimap_tracking_enabled_var = tk.BooleanVar(value=False)
        self.minimap_region_summary_var = tk.StringVar(value="Minimapa: nie ustawiono regionu")
        self.minimap_left_var = tk.StringVar(value="0")
        self.minimap_top_var = tk.StringVar(value="0")
        self.minimap_width_var = tk.StringVar(value="0")
        self.minimap_height_var = tk.StringVar(value="0")
        self.player_anchor_enabled_var = tk.BooleanVar(value=False)
        self.player_anchor_file_var = tk.StringVar(value="")
        self.player_anchor_threshold_var = tk.StringVar(value="0.80")
        self.player_anchor_interval_var = tk.StringVar(value="6.00")
        self.proximity_combat_enabled_var = tk.BooleanVar(value=False)
        self.proximity_orbit_enabled_var = tk.BooleanVar(value=True)
        self.proximity_region_summary_var = tk.StringVar(value="Bliski combat: nie ustawiono regionu")
        self.proximity_left_var = tk.StringVar(value="0")
        self.proximity_top_var = tk.StringVar(value="0")
        self.proximity_width_var = tk.StringVar(value="0")
        self.proximity_height_var = tk.StringVar(value="0")
        self.window_query_var = tk.StringVar(value="")
        self.window_selected_var = tk.StringVar(value="Brak wybranego okna")
        self.focus_target_window_var = tk.BooleanVar(value=True)
        self.window_combo: ttk.Combobox | None = None
        self.window_matches: list[WindowInfo] = []
        self.selected_window: WindowInfo | None = None
        self.bot_content: ttk.Frame | None = None
        self.bot_scroll_canvas: tk.Canvas | None = None
        self.target_filter_vars: dict[str, tk.BooleanVar] = {}
        self.target_filter_frames: dict[str, tk.Frame] = {}
        self.target_filter_canvases: dict[str, tk.Canvas] = {}
        self.item_filter_vars: dict[str, tk.BooleanVar] = {}
        self.item_filter_frame: ttk.Frame | None = None
        self.item_picker_enabled_var = tk.BooleanVar(value=True)
        self.item_pick_with_key_z_var = tk.BooleanVar(value=False)
        self.item_pick_interval_var = tk.StringVar(value="0.25")
        self.auto_respawn_enabled_var = tk.BooleanVar(value=False)
        self.auto_respawn_file_var = tk.StringVar(value="")
        self.auto_respawn_threshold_var = tk.StringVar(value="0.82")
        self.auto_respawn_click_delay_var = tk.StringVar(value="0.40")
        self.auto_respawn_post_pause_var = tk.StringVar(value="1.60")
        self.auto_keys_enabled_var = tk.BooleanVar(value=False)
        self.auto_key_interval_vars: dict[str, tk.StringVar] = {
            key_name: tk.StringVar(value="")
            for key_name in AUTO_SKILL_KEYS
        }
        self.auto_key_press_count_var = tk.StringVar(value="2")
        self.auto_key_press_hold_var = tk.StringVar(value="0.05")
        self.auto_key_press_gap_var = tk.StringVar(value="0.04")
        self.auto_key_use_key_down_up_var = tk.BooleanVar(value=True)
        self.health_potion_enabled_var = tk.BooleanVar(value=False)
        self.hp_threshold_var = tk.StringVar(value="70.0")
        self.hp_region_summary_var = tk.StringVar(value="HP bar: nie ustawiono regionu")
        self.hp_left_var = tk.StringVar(value="0")
        self.hp_top_var = tk.StringVar(value="0")
        self.hp_width_var = tk.StringVar(value="0")
        self.hp_height_var = tk.StringVar(value="0")
        self.simple_forward_key_var = tk.StringVar(value="w")
        self.simple_backward_key_var = tk.StringVar(value="s")
        self.simple_move_hold_var = tk.StringVar(value="0.60")
        self.simple_move_pause_var = tk.StringVar(value="0.08")
        self.simple_lost_timeout_var = tk.StringVar(value="0.45")
        self.simple_click_on_detect_var = tk.BooleanVar(value=True)
        self.simple_start_btn: ttk.Button | None = None
        self.simple_stop_btn: ttk.Button | None = None
        self.simple_preview_check: ttk.Checkbutton | None = None
        self.config_path = self.project_dir / "bot_config.json"
        self.templates_dir = self.project_dir / "templates" / "targets"
        self.templates_dir.mkdir(parents=True, exist_ok=True)
        self.respawn_templates_dir = self.project_dir / "templates" / "respawn"
        self.respawn_templates_dir.mkdir(parents=True, exist_ok=True)
        self.targets_cache: list[dict[str, Any]] = []
        self.targets_tree: ttk.Treeview | None = None
        self.target_name_var = tk.StringVar()
        self.target_file_var = tk.StringVar()
        self.target_threshold_var = tk.StringVar(value="0.85")
        self.target_selected_index: int | None = None
        self._target_thumbnails: list[Any] = []
        self._preview_photo: Any = None
        self._preview_label: tk.Label | None = None
        self._preview_info_var: tk.StringVar = tk.StringVar(value="")
        self.target_category_var = tk.StringVar(value="metin")
        self.category_trees: dict[str, ttk.Treeview] = {}
        self.target_icon_var = tk.StringVar()
        self._filter_icon_refs: list[Any] = []
        self._editor_window: tk.Toplevel | None = None

        self.hotkey_label_var = tk.StringVar(value="F9")
        self._hotkey_vk: int = 0x78  # VK_F9
        self._HOTKEY_ID = 42
        self._hotkey_stop = threading.Event()
        self._hotkey_thread: threading.Thread | None = None

        self._setup_styles()
        self._build_ui()
        self.set_status("Idle", "idle")
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(100, self.flush_logs)
        self._load_hotkey_from_config()
        self.root.after(600, self._start_hotkey_listener)

    def _setup_styles(self) -> None:
        self.palette = {
            "bg": "#0d1117",
            "panel": "#161b22",
            "panel_alt": "#21262d",
            "text": "#e6edf3",
            "muted": "#7d8590",
            "accent": "#1f6feb",
            "success": "#238636",
            "danger": "#da3633",
            "warn": "#d29922",
            "border": "#30363d",
            "log_bg": "#0d1117",
            "log_fg": "#c9d1d9",
            "log_ui": "#58a6ff",
            "log_test": "#3fb950",
            "log_error": "#f85149",
            "log_muted": "#7d8590",
            "log_input": "#e8a317",
        }

        self.root.configure(bg=self.palette["bg"])
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        p = self.palette
        style.configure("App.TFrame", background=p["bg"])
        style.configure("Panel.TFrame", background=p["panel"])
        style.configure("PanelAlt.TFrame", background=p["panel_alt"])

        style.configure("Title.TLabel", background=p["panel"], foreground=p["text"], font=("Segoe UI Semibold", 16))
        style.configure("Subtitle.TLabel", background=p["panel"], foreground=p["muted"], font=("Segoe UI", 10))
        style.configure("Body.TLabel", background=p["panel"], foreground=p["text"], font=("Segoe UI", 10))
        style.configure("Hint.TLabel", background=p["panel"], foreground=p["muted"], font=("Segoe UI", 9))

        style.configure("Section.TLabelframe", background=p["panel"], bordercolor=p["border"], borderwidth=1, relief="solid")
        style.configure("Section.TLabelframe.Label", background=p["panel"], foreground=p["accent"], font=("Segoe UI Semibold", 10))

        style.configure("StatusIdle.TLabel", background=p["panel_alt"], foreground=p["muted"], padding=(12, 5), font=("Segoe UI Semibold", 10))
        style.configure("StatusRun.TLabel", background="#0f2b1a", foreground="#3fb950", padding=(12, 5), font=("Segoe UI Semibold", 10))
        style.configure("StatusWarn.TLabel", background="#271c0a", foreground="#d29922", padding=(12, 5), font=("Segoe UI Semibold", 10))

        style.configure("Primary.TButton", font=("Segoe UI Semibold", 10), padding=(12, 7),
            background=p["success"], foreground="#ffffff", bordercolor=p["success"], focuscolor=p["success"])
        style.map("Primary.TButton",
            background=[("active", "#2ea043"), ("pressed", "#196c2e"), ("disabled", p["panel_alt"])],
            foreground=[("active", "#ffffff"), ("disabled", p["muted"])],
            bordercolor=[("active", "#2ea043")])

        style.configure("Danger.TButton", font=("Segoe UI Semibold", 10), padding=(12, 7),
            background=p["danger"], foreground="#ffffff", bordercolor=p["danger"], focuscolor=p["danger"])
        style.map("Danger.TButton",
            background=[("active", "#f85149"), ("pressed", "#b91c1c"), ("disabled", p["panel_alt"])],
            foreground=[("active", "#ffffff"), ("disabled", p["muted"])],
            bordercolor=[("active", "#f85149")])

        style.configure("Accent.TButton", font=("Segoe UI Semibold", 10), padding=(12, 7),
            background=p["accent"], foreground="#ffffff", bordercolor=p["accent"], focuscolor=p["accent"])
        style.map("Accent.TButton",
            background=[("active", "#388bfd"), ("pressed", "#1158c7"), ("disabled", p["panel_alt"])],
            foreground=[("active", "#ffffff"), ("disabled", p["muted"])],
            bordercolor=[("active", "#388bfd")])

        style.configure("Secondary.TButton", font=("Segoe UI", 10), padding=(10, 6),
            background=p["panel_alt"], foreground=p["text"], bordercolor=p["border"], focuscolor=p["border"])
        style.map("Secondary.TButton",
            background=[("active", "#30363d"), ("pressed", p["panel"]), ("disabled", p["bg"])],
            foreground=[("active", p["text"]), ("disabled", p["muted"])],
            bordercolor=[("active", "#8b949e")])

        style.configure("TNotebook", background=p["bg"], borderwidth=0, tabmargins=0)
        style.configure("TNotebook.Tab", font=("Segoe UI Semibold", 10), padding=(14, 8),
            background=p["panel_alt"], foreground=p["muted"], bordercolor=p["border"])
        style.map("TNotebook.Tab",
            background=[("selected", p["panel"]), ("active", p["panel"])],
            foreground=[("selected", p["text"]), ("active", p["text"])],
            bordercolor=[("selected", p["accent"])])

        style.configure("Treeview", background=p["panel_alt"], foreground=p["text"],
            fieldbackground=p["panel_alt"], borderwidth=0, rowheight=28, font=("Segoe UI", 10))
        style.configure("Treeview.Heading", background=p["panel"], foreground=p["muted"],
            font=("Segoe UI Semibold", 10), borderwidth=0, relief="flat")
        style.map("Treeview",
            background=[("selected", p["accent"])],
            foreground=[("selected", "#ffffff")])

        style.configure("TEntry", fieldbackground=p["panel_alt"], foreground=p["text"],
            bordercolor=p["border"], insertcolor=p["text"],
            selectbackground=p["accent"], selectforeground="#ffffff")
        style.map("TEntry",
            bordercolor=[("focus", p["accent"])],
            fieldbackground=[("disabled", p["bg"])])

        style.configure("TCombobox", fieldbackground=p["panel_alt"], foreground=p["text"],
            background=p["panel_alt"], selectbackground=p["accent"],
            bordercolor=p["border"], arrowcolor=p["muted"])
        style.map("TCombobox",
            fieldbackground=[("readonly", p["panel_alt"]), ("disabled", p["bg"])],
            bordercolor=[("focus", p["accent"])],
            arrowcolor=[("active", p["text"])])

        style.configure("TScrollbar", background=p["panel_alt"], troughcolor=p["bg"],
            bordercolor=p["bg"], arrowcolor=p["muted"], relief="flat")
        style.map("TScrollbar", background=[("active", "#8b949e")])

        style.configure("TCheckbutton", background=p["panel"], foreground=p["text"],
            font=("Segoe UI", 10), focuscolor=p["panel"])
        style.map("TCheckbutton",
            background=[("active", p["panel"])],
            foreground=[("active", p["text"])])

        style.configure("TRadiobutton", background=p["panel"], foreground=p["text"],
            font=("Segoe UI", 10), focuscolor=p["panel"])
        style.map("TRadiobutton",
            background=[("active", p["panel"])],
            foreground=[("active", p["text"])])

    def _build_ui(self) -> None:
        app = ttk.Frame(self.root, style="App.TFrame", padding=14)
        app.pack(fill=tk.BOTH, expand=True)

        header = ttk.Frame(app, style="Panel.TFrame", padding=(14, 7))
        header.pack(fill=tk.X, pady=(0, 8))
        header.columnconfigure(0, weight=1)

        ttk.Label(header, text="Screen Bot Control Panel", style="Title.TLabel").grid(row=0, column=0, sticky=tk.W)
        self.status_badge = ttk.Label(header, textvariable=self.status_var, style="StatusIdle.TLabel")
        self.status_badge.grid(row=0, column=1, sticky=tk.E)

        notebook = ttk.Notebook(app)
        notebook.pack(fill=tk.BOTH, expand=True)

        self.bot_tab = ttk.Frame(notebook, style="Panel.TFrame", padding=12)
        self.simple_tab = ttk.Frame(notebook, style="Panel.TFrame", padding=12)
        self.targets_tab = ttk.Frame(notebook, style="Panel.TFrame", padding=12)
        self.test_tab = ttk.Frame(notebook, style="Panel.TFrame", padding=12)
        self.logs_tab = ttk.Frame(notebook, style="Panel.TFrame", padding=12)

        notebook.add(self.bot_tab, text="Bot")
        notebook.add(self.simple_tab, text="Simple Bot")
        notebook.add(self.targets_tab, text="Targets")
        notebook.add(self.test_tab, text="Input Test")
        notebook.add(self.logs_tab, text="Logs")

        self._setup_scrollable_bot_tab()
        self._build_bot_tab()
        self._build_simple_tab()
        self._build_targets_tab()
        self._build_test_tab()
        self._build_logs_tab()

    def _setup_scrollable_bot_tab(self) -> None:
        container = ttk.Frame(self.bot_tab, style="Panel.TFrame")
        container.pack(fill=tk.BOTH, expand=True)

        canvas = tk.Canvas(
            container,
            borderwidth=0,
            highlightthickness=0,
            background=self.palette["panel"],
        )
        scrollbar = ttk.Scrollbar(container, orient=tk.VERTICAL, command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        inner = ttk.Frame(canvas, style="Panel.TFrame")
        window_id = canvas.create_window((0, 0), window=inner, anchor="nw")

        def _on_inner_config(_event: tk.Event) -> None:
            canvas.configure(scrollregion=canvas.bbox("all"))

        def _on_canvas_config(event: tk.Event) -> None:
            canvas.itemconfigure(window_id, width=event.width)

        def _on_mousewheel(event: tk.Event) -> None:
            delta = getattr(event, "delta", 0)
            if delta:
                canvas.yview_scroll(int(-delta / 120), "units")

        def _bind_mousewheel(_event: tk.Event) -> None:
            self.root.bind_all("<MouseWheel>", _on_mousewheel)

        def _unbind_mousewheel(_event: tk.Event) -> None:
            self.root.unbind_all("<MouseWheel>")

        inner.bind("<Configure>", _on_inner_config)
        canvas.bind("<Configure>", _on_canvas_config)
        canvas.bind("<Enter>", _bind_mousewheel)
        canvas.bind("<Leave>", _unbind_mousewheel)
        inner.bind("<Enter>", _bind_mousewheel)
        inner.bind("<Leave>", _unbind_mousewheel)

        self.bot_scroll_canvas = canvas
        self.bot_content = inner

    def _build_bot_tab(self) -> None:
        parent = self.bot_content if self.bot_content is not None else self.bot_tab

        top_row = ttk.Frame(parent, style="Panel.TFrame")
        top_row.pack(fill=tk.X, pady=(0, 10))
        top_row.columnconfigure(0, weight=3)
        top_row.columnconfigure(1, weight=1)

        region_frame = ttk.LabelFrame(top_row, text="Capture Region", style="Section.TLabelframe", padding=10)
        region_frame.grid(row=0, column=0, sticky=tk.NSEW, padx=(0, 6))
        region_frame.columnconfigure(0, weight=1)

        picker_btn = ttk.Button(
            region_frame,
            text="Zaznacz region na ekranie",
            style="Accent.TButton",
            command=self.open_region_picker,
        )
        picker_btn.grid(row=0, column=0, sticky=tk.EW)
        ttk.Label(
            region_frame,
            textvariable=self.region_summary_var,
            style="Hint.TLabel",
        ).grid(row=1, column=0, sticky=tk.W, pady=(6, 0))
        ttk.Label(
            region_frame,
            text="Przeciągnij w trybie zaznaczania, by zapisać nowy obszar.",
            style="Hint.TLabel",
        ).grid(row=2, column=0, sticky=tk.W, pady=(0, 0))

        minimap_enabled_chk = ttk.Checkbutton(
            region_frame,
            text="Pilnuj strefy po minimapie",
            variable=self.minimap_tracking_enabled_var,
            command=self._save_minimap_settings,
        )
        minimap_enabled_chk.grid(row=3, column=0, sticky=tk.W, pady=(10, 0))
        picker_minimap_btn = ttk.Button(
            region_frame,
            text="Zaznacz strefę minimapy",
            style="Secondary.TButton",
            command=self.open_minimap_region_picker,
        )
        picker_minimap_btn.grid(row=4, column=0, sticky=tk.EW, pady=(6, 0))
        ttk.Label(
            region_frame,
            textvariable=self.minimap_region_summary_var,
            style="Hint.TLabel",
            wraplength=420,
            justify=tk.LEFT,
        ).grid(row=5, column=0, sticky=tk.W, pady=(6, 0))
        proximity_enabled_chk = ttk.Checkbutton(
            region_frame,
            text="Trzymaj spację przy bliskich mobach",
            variable=self.proximity_combat_enabled_var,
            command=self._save_proximity_combat_settings,
        )
        proximity_enabled_chk.grid(row=6, column=0, sticky=tk.W, pady=(10, 0))
        proximity_orbit_chk = ttk.Checkbutton(
            region_frame,
            text="Orbitowanie WSAD + spacja",
            variable=self.proximity_orbit_enabled_var,
            command=self._save_proximity_combat_settings,
        )
        proximity_orbit_chk.grid(row=7, column=0, sticky=tk.W, pady=(4, 0))
        picker_proximity_btn = ttk.Button(
            region_frame,
            text="Zaznacz obszar blisko gracza",
            style="Secondary.TButton",
            command=self.open_proximity_region_picker,
        )
        picker_proximity_btn.grid(row=8, column=0, sticky=tk.EW, pady=(6, 0))
        ttk.Label(
            region_frame,
            textvariable=self.proximity_region_summary_var,
            style="Hint.TLabel",
            wraplength=420,
            justify=tk.LEFT,
        ).grid(row=9, column=0, sticky=tk.W, pady=(6, 0))

        window_frame = ttk.LabelFrame(top_row, text="Target Window", style="Section.TLabelframe", padding=8)
        window_frame.grid(row=0, column=1, sticky=tk.NSEW, padx=(6, 0))
        window_frame.columnconfigure(0, weight=1)

        self.window_combo = ttk.Combobox(window_frame, state="readonly")
        self.window_combo.grid(row=0, column=0, sticky=tk.EW)
        self.window_combo.bind("<<ComboboxSelected>>", self._on_window_selected)
        self.window_combo.bind("<Button-1>", lambda _event: self._refresh_window_matches(log=False, select_first=False))
        self.window_controls.append(self.window_combo)

        bottom_row = ttk.Frame(parent, style="Panel.TFrame")
        bottom_row.pack(fill=tk.X, pady=(0, 10))
        bottom_row.columnconfigure(0, weight=1)
        bottom_row.columnconfigure(1, weight=1)

        filter_frame = ttk.LabelFrame(bottom_row, text="Target filter", style="Section.TLabelframe", padding=(10, 6))
        filter_frame.grid(row=0, column=0, sticky=tk.NSEW, padx=(0, 4))

        filter_nb = ttk.Notebook(filter_frame)
        filter_nb.pack(fill=tk.BOTH, expand=True)

        for _fcat in COMBAT_FILTER_CATEGORIES:
            _ftab = ttk.Frame(filter_nb, style="Panel.TFrame")
            filter_nb.add(_ftab, text=f"  {CATEGORY_LABELS[_fcat]}  ")
            _fcanvas = tk.Canvas(_ftab, height=100, borderwidth=0, highlightthickness=0,
                                 background=self.palette["panel"])
            _fscroll = ttk.Scrollbar(_ftab, orient=tk.VERTICAL, command=_fcanvas.yview)
            _fcanvas.configure(yscrollcommand=_fscroll.set)
            _fscroll.pack(side=tk.RIGHT, fill=tk.Y)
            _fcanvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
            _finner = ttk.Frame(_fcanvas, style="Panel.TFrame")
            _fwin = _fcanvas.create_window((0, 0), window=_finner, anchor="nw")
            def _on_finner_cfg(e: tk.Event, c: tk.Canvas = _fcanvas) -> None:
                c.configure(scrollregion=c.bbox("all"))
            def _on_fcanvas_cfg(e: tk.Event, c: tk.Canvas = _fcanvas, w: int = _fwin) -> None:
                c.itemconfigure(w, width=e.width)
            def _bind_fwheel(_e: tk.Event, c: tk.Canvas = _fcanvas) -> None:
                self.root.bind_all("<MouseWheel>", lambda ev, _c=c: _c.yview_scroll(int(-getattr(ev, "delta", 0) / 120), "units") if getattr(ev, "delta", 0) else None)
            def _unbind_fwheel(_e: tk.Event) -> None:
                self.root.unbind_all("<MouseWheel>")
            _finner.bind("<Configure>", _on_finner_cfg)
            _fcanvas.bind("<Configure>", _on_fcanvas_cfg)
            _fcanvas.bind("<Enter>", _bind_fwheel)
            _fcanvas.bind("<Leave>", _unbind_fwheel)
            _finner.bind("<Enter>", _bind_fwheel)
            _finner.bind("<Leave>", _unbind_fwheel)
            self.target_filter_frames[_fcat] = _finner
            self.target_filter_canvases[_fcat] = _fcanvas

        ttk.Label(
            filter_frame,
            text='Zaznaczenie zapisuje sie automatycznie. Brak zaznaczenia znaczy "wszystkie".',
            style="Hint.TLabel",
        ).pack(anchor=tk.W, pady=(4, 0))

        item_picker_frame = ttk.LabelFrame(bottom_row, text="Item picker", style="Section.TLabelframe", padding=(10, 6))
        item_picker_frame.grid(row=0, column=1, sticky=tk.NSEW, padx=(4, 0))
        top_item_row = ttk.Frame(item_picker_frame, style="Panel.TFrame")
        top_item_row.pack(fill=tk.X)
        ttk.Checkbutton(
            top_item_row,
            text="Włącz podnoszenie itemów",
            variable=self.item_picker_enabled_var,
            command=self._save_item_picker_settings,
        ).pack(side=tk.LEFT, anchor=tk.W)
        ttk.Checkbutton(
            top_item_row,
            text="Podnoś klawiszem Z",
            variable=self.item_pick_with_key_z_var,
            command=self._save_item_picker_settings,
        ).pack(side=tk.LEFT, anchor=tk.W, padx=(12, 0))

        interval_row = ttk.Frame(item_picker_frame, style="Panel.TFrame")
        interval_row.pack(fill=tk.X, pady=(6, 4))
        ttk.Label(interval_row, text="Interwał kliku (s):", style="Body.TLabel").pack(side=tk.LEFT)
        interval_entry = ttk.Entry(interval_row, textvariable=self.item_pick_interval_var, width=8)
        interval_entry.pack(side=tk.LEFT, padx=(8, 0))
        interval_entry.bind("<FocusOut>", lambda _e: self._save_item_picker_settings())
        interval_entry.bind("<Return>", lambda _e: self._save_item_picker_settings())
        self.input_entries.append(interval_entry)

        item_canvas = tk.Canvas(
            item_picker_frame,
            height=76,
            borderwidth=0,
            highlightthickness=0,
            background=self.palette["panel"],
        )
        item_scroll = ttk.Scrollbar(item_picker_frame, orient=tk.VERTICAL, command=item_canvas.yview)
        item_canvas.configure(yscrollcommand=item_scroll.set)
        item_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        item_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.item_filter_frame = ttk.Frame(item_canvas, style="Panel.TFrame")
        item_win = item_canvas.create_window((0, 0), window=self.item_filter_frame, anchor="nw")

        def _on_item_inner_cfg(_e: tk.Event) -> None:
            item_canvas.configure(scrollregion=item_canvas.bbox("all"))

        def _on_item_canvas_cfg(e: tk.Event) -> None:
            item_canvas.itemconfigure(item_win, width=e.width)

        self.item_filter_frame.bind("<Configure>", _on_item_inner_cfg)
        item_canvas.bind("<Configure>", _on_item_canvas_cfg)
        ttk.Label(
            item_picker_frame,
            text="Dodaj targety z kategorią 'Itemy' w zakładce Targets.",
            style="Hint.TLabel",
        ).pack(anchor=tk.W, pady=(4, 0))

        respawn_hp_row = ttk.Frame(parent, style="Panel.TFrame")
        respawn_hp_row.pack(fill=tk.X, pady=(0, 10))
        respawn_hp_row.columnconfigure(0, weight=1)
        respawn_hp_row.columnconfigure(1, weight=1)

        respawn_frame = ttk.LabelFrame(respawn_hp_row, text="Auto wstawanie", style="Section.TLabelframe", padding=(10, 8))
        respawn_frame.grid(row=0, column=0, sticky=tk.NSEW, padx=(0, 4))
        top_respawn_row = ttk.Frame(respawn_frame, style="Panel.TFrame")
        top_respawn_row.pack(fill=tk.X)
        ttk.Checkbutton(
            top_respawn_row,
            text="Włącz automatyczne wstawanie",
            variable=self.auto_respawn_enabled_var,
            command=self._save_auto_respawn_settings,
        ).pack(side=tk.LEFT, anchor=tk.W)
        ttk.Button(
            top_respawn_row,
            text="Wybierz screen",
            style="Secondary.TButton",
            command=self._pick_auto_respawn_file,
        ).pack(side=tk.RIGHT)
        file_row = ttk.Frame(respawn_frame, style="Panel.TFrame")
        file_row.pack(fill=tk.X, pady=(6, 4))
        ttk.Label(file_row, text="Template:", style="Body.TLabel").pack(side=tk.LEFT)
        respawn_file_entry = ttk.Entry(file_row, textvariable=self.auto_respawn_file_var)
        respawn_file_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(8, 0))
        respawn_file_entry.bind("<FocusOut>", lambda _e: self._save_auto_respawn_settings())
        respawn_file_entry.bind("<Return>", lambda _e: self._save_auto_respawn_settings())
        self.input_entries.append(respawn_file_entry)
        settings_respawn_row = ttk.Frame(respawn_frame, style="Panel.TFrame")
        settings_respawn_row.pack(fill=tk.X, pady=(2, 2))
        ttk.Label(settings_respawn_row, text="Threshold:", style="Body.TLabel").pack(side=tk.LEFT)
        threshold_entry = ttk.Entry(settings_respawn_row, textvariable=self.auto_respawn_threshold_var, width=6)
        threshold_entry.pack(side=tk.LEFT, padx=(4, 8))
        threshold_entry.bind("<FocusOut>", lambda _e: self._save_auto_respawn_settings())
        threshold_entry.bind("<Return>", lambda _e: self._save_auto_respawn_settings())
        self.input_entries.append(threshold_entry)
        ttk.Label(settings_respawn_row, text="Klik po (s):", style="Body.TLabel").pack(side=tk.LEFT)
        delay_entry = ttk.Entry(settings_respawn_row, textvariable=self.auto_respawn_click_delay_var, width=6)
        delay_entry.pack(side=tk.LEFT, padx=(4, 8))
        delay_entry.bind("<FocusOut>", lambda _e: self._save_auto_respawn_settings())
        delay_entry.bind("<Return>", lambda _e: self._save_auto_respawn_settings())
        self.input_entries.append(delay_entry)
        ttk.Label(settings_respawn_row, text="Pauza (s):", style="Body.TLabel").pack(side=tk.LEFT)
        pause_entry = ttk.Entry(settings_respawn_row, textvariable=self.auto_respawn_post_pause_var, width=6)
        pause_entry.pack(side=tk.LEFT, padx=(4, 0))
        pause_entry.bind("<FocusOut>", lambda _e: self._save_auto_respawn_settings())
        pause_entry.bind("<Return>", lambda _e: self._save_auto_respawn_settings())
        self.input_entries.append(pause_entry)
        ttk.Label(
            respawn_frame,
            text="Screen z przyciskiem respawnu. Bot kliknie środek po ustawionym czasie.",
            style="Hint.TLabel",
            wraplength=400,
            justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(4, 0))

        ttk.Separator(respawn_frame, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=(8, 8))
        anchor_top_row = ttk.Frame(respawn_frame, style="Panel.TFrame")
        anchor_top_row.pack(fill=tk.X)
        ttk.Checkbutton(
            anchor_top_row,
            text="Włącz klikanie nicku gracza",
            variable=self.player_anchor_enabled_var,
            command=self._save_player_anchor_settings,
        ).pack(side=tk.LEFT, anchor=tk.W)
        ttk.Button(
            anchor_top_row,
            text="Wybierz screen nicku",
            style="Secondary.TButton",
            command=self._pick_player_anchor_file,
        ).pack(side=tk.RIGHT)
        anchor_file_row = ttk.Frame(respawn_frame, style="Panel.TFrame")
        anchor_file_row.pack(fill=tk.X, pady=(6, 4))
        ttk.Label(anchor_file_row, text="Nick template:", style="Body.TLabel").pack(side=tk.LEFT)
        anchor_file_entry = ttk.Entry(anchor_file_row, textvariable=self.player_anchor_file_var)
        anchor_file_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(8, 0))
        anchor_file_entry.bind("<FocusOut>", lambda _e: self._save_player_anchor_settings())
        anchor_file_entry.bind("<Return>", lambda _e: self._save_player_anchor_settings())
        self.input_entries.append(anchor_file_entry)
        anchor_settings_row = ttk.Frame(respawn_frame, style="Panel.TFrame")
        anchor_settings_row.pack(fill=tk.X, pady=(2, 2))
        ttk.Label(anchor_settings_row, text="Threshold:", style="Body.TLabel").pack(side=tk.LEFT)
        anchor_threshold_entry = ttk.Entry(anchor_settings_row, textvariable=self.player_anchor_threshold_var, width=6)
        anchor_threshold_entry.pack(side=tk.LEFT, padx=(4, 8))
        anchor_threshold_entry.bind("<FocusOut>", lambda _e: self._save_player_anchor_settings())
        anchor_threshold_entry.bind("<Return>", lambda _e: self._save_player_anchor_settings())
        self.input_entries.append(anchor_threshold_entry)
        ttk.Label(anchor_settings_row, text="Opóźnienie skanu (s):", style="Body.TLabel").pack(side=tk.LEFT)
        anchor_interval_entry = ttk.Entry(anchor_settings_row, textvariable=self.player_anchor_interval_var, width=6)
        anchor_interval_entry.pack(side=tk.LEFT, padx=(4, 0))
        anchor_interval_entry.bind("<FocusOut>", lambda _e: self._save_player_anchor_settings())
        anchor_interval_entry.bind("<Return>", lambda _e: self._save_player_anchor_settings())
        self.input_entries.append(anchor_interval_entry)
        ttk.Label(
            respawn_frame,
            text="Gdy nick zniknie, bot odczekuje ustawiony czas, uruchamia skan i po ponownym wykryciu klika nick.",
            style="Hint.TLabel",
            wraplength=400,
            justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(4, 0))

        hp_potion_frame = ttk.LabelFrame(respawn_hp_row, text="Auto HP mikstury", style="Section.TLabelframe", padding=(10, 8))
        hp_potion_frame.grid(row=0, column=1, sticky=tk.NSEW, padx=(4, 0))
        top_hp_row = ttk.Frame(hp_potion_frame, style="Panel.TFrame")
        top_hp_row.pack(fill=tk.X)
        ttk.Checkbutton(
            top_hp_row,
            text="Włącz auto picie czerwonych miksturek",
            variable=self.health_potion_enabled_var,
            command=self._save_hp_potion_settings,
        ).pack(side=tk.LEFT, anchor=tk.W)
        ttk.Button(
            top_hp_row,
            text="Zaznacz pasek HP",
            style="Secondary.TButton",
            command=self.open_hp_region_picker,
        ).pack(side=tk.RIGHT)
        settings_hp_row = ttk.Frame(hp_potion_frame, style="Panel.TFrame")
        settings_hp_row.pack(fill=tk.X, pady=(6, 4))
        ttk.Label(settings_hp_row, text="Próg HP (%):", style="Body.TLabel").pack(side=tk.LEFT)
        hp_threshold_entry = ttk.Entry(settings_hp_row, textvariable=self.hp_threshold_var, width=6)
        hp_threshold_entry.pack(side=tk.LEFT, padx=(4, 10))
        hp_threshold_entry.bind("<FocusOut>", lambda _e: self._save_hp_potion_settings())
        hp_threshold_entry.bind("<Return>", lambda _e: self._save_hp_potion_settings())
        self.input_entries.append(hp_threshold_entry)
        ttk.Label(
            hp_potion_frame,
            textvariable=self.hp_region_summary_var,
            style="Hint.TLabel",
            wraplength=400,
            justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(2, 0))
        ttk.Label(
            hp_potion_frame,
            text="Zaznacz cały pasek HP. Bot mierzy procent czerwieni i naciska '1' gdy HP poniżej progu.",
            style="Hint.TLabel",
            wraplength=400,
            justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(4, 0))

        auto_keys_frame = ttk.LabelFrame(parent, text="Auto klawisze", style="Section.TLabelframe", padding=(10, 8))
        auto_keys_frame.pack(fill=tk.X, pady=(0, 10))
        ttk.Checkbutton(
            auto_keys_frame,
            text="Włącz automatyczne klawisze",
            variable=self.auto_keys_enabled_var,
            command=self._save_auto_keys_settings,
        ).pack(anchor=tk.W)
        ttk.Label(
            auto_keys_frame,
            text="Ustaw interwał (sekundy) dla klawiszy 1-4, F1-F4. Puste pole = wyłączone.",
            style="Hint.TLabel",
        ).pack(anchor=tk.W, pady=(3, 6))

        auto_keys_grid = ttk.Frame(auto_keys_frame, style="Panel.TFrame")
        auto_keys_grid.pack(fill=tk.X)
        for idx, key_name in enumerate(AUTO_SKILL_KEYS):
            row = idx // 4
            col = idx % 4
            cell = ttk.Frame(auto_keys_grid, style="Panel.TFrame")
            cell.grid(row=row, column=col, sticky=tk.W, padx=(0, 14), pady=(0, 4))
            ttk.Label(cell, text=f"{key_name.upper()} (s):", style="Body.TLabel").pack(side=tk.LEFT)
            entry = ttk.Entry(cell, textvariable=self.auto_key_interval_vars[key_name], width=7)
            entry.pack(side=tk.LEFT, padx=(6, 0))
            entry.bind("<FocusOut>", lambda _e: self._save_auto_keys_settings())
            entry.bind("<Return>", lambda _e: self._save_auto_keys_settings())
            self.input_entries.append(entry)

        auto_keys_cast_row = ttk.Frame(auto_keys_frame, style="Panel.TFrame")
        auto_keys_cast_row.pack(fill=tk.X, pady=(6, 0))
        ttk.Checkbutton(
            auto_keys_cast_row,
            text="Pewniejszy cast (key_down/up)",
            variable=self.auto_key_use_key_down_up_var,
            command=self._save_auto_keys_settings,
        ).pack(side=tk.LEFT)
        ttk.Label(auto_keys_cast_row, text="Ilość:", style="Body.TLabel").pack(side=tk.LEFT, padx=(12, 4))
        auto_key_press_count_entry = ttk.Entry(auto_keys_cast_row, textvariable=self.auto_key_press_count_var, width=4)
        auto_key_press_count_entry.pack(side=tk.LEFT)
        auto_key_press_count_entry.bind("<FocusOut>", lambda _e: self._save_auto_keys_settings())
        auto_key_press_count_entry.bind("<Return>", lambda _e: self._save_auto_keys_settings())
        self.input_entries.append(auto_key_press_count_entry)
        ttk.Label(auto_keys_cast_row, text="Hold (s):", style="Body.TLabel").pack(side=tk.LEFT, padx=(10, 4))
        auto_key_press_hold_entry = ttk.Entry(auto_keys_cast_row, textvariable=self.auto_key_press_hold_var, width=6)
        auto_key_press_hold_entry.pack(side=tk.LEFT)
        auto_key_press_hold_entry.bind("<FocusOut>", lambda _e: self._save_auto_keys_settings())
        auto_key_press_hold_entry.bind("<Return>", lambda _e: self._save_auto_keys_settings())
        self.input_entries.append(auto_key_press_hold_entry)
        ttk.Label(auto_keys_cast_row, text="Przerwa (s):", style="Body.TLabel").pack(side=tk.LEFT, padx=(10, 4))
        auto_key_press_gap_entry = ttk.Entry(auto_keys_cast_row, textvariable=self.auto_key_press_gap_var, width=6)
        auto_key_press_gap_entry.pack(side=tk.LEFT)
        auto_key_press_gap_entry.bind("<FocusOut>", lambda _e: self._save_auto_keys_settings())
        auto_key_press_gap_entry.bind("<Return>", lambda _e: self._save_auto_keys_settings())
        self.input_entries.append(auto_key_press_gap_entry)

        run_frame = ttk.LabelFrame(parent, text="Run", style="Section.TLabelframe", padding=10)
        run_frame.pack(fill=tk.X)
        run_frame.columnconfigure(0, weight=1)
        run_frame.columnconfigure(1, weight=1)

        self.preview_check = ttk.Checkbutton(run_frame, text="Preview window", variable=self.preview_var)
        self.preview_check.grid(row=0, column=0, sticky=tk.W)
        self.best_only_check = ttk.Checkbutton(
            run_frame,
            text="Pokaż tylko najlepsze dopasowanie",
            variable=self.show_only_best_var,
            command=self._save_show_only_best,
        )
        self.best_only_check.grid(row=1, column=0, sticky=tk.W, pady=(4, 0))

        buttons = ttk.Frame(run_frame, style="Panel.TFrame")
        buttons.grid(row=0, column=1, sticky=tk.E)

        self.preview_btn = ttk.Button(
            buttons, text="Preview", style="Secondary.TButton", command=self.toggle_preview_only
        )
        self.preview_btn.pack(side=tk.LEFT, padx=(0, 8))
        self.start_btn = ttk.Button(buttons, text="Start bot", style="Primary.TButton", command=self.start_bot)
        self.start_btn.pack(side=tk.LEFT, padx=(0, 8))
        self.stop_btn = ttk.Button(
            buttons,
            text="Stop bot",
            style="Danger.TButton",
            command=self.stop_bot,
            state=tk.DISABLED,
        )
        self.stop_btn.pack(side=tk.LEFT)

        hotkey_row = ttk.Frame(run_frame, style="Panel.TFrame")
        hotkey_row.grid(row=2, column=0, columnspan=2, sticky=tk.W, pady=(8, 0))
        ttk.Label(hotkey_row, text="Hotkey:", style="Body.TLabel").pack(side=tk.LEFT)
        ttk.Label(hotkey_row, textvariable=self.hotkey_label_var, style="Body.TLabel",
                  font=("Segoe UI Semibold", 10)).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(hotkey_row, text="Zmień klawisz", style="Secondary.TButton",
                   command=self._capture_hotkey).pack(side=tk.LEFT, padx=(10, 0))
        ttk.Label(hotkey_row, text="  — toggle start/stop bota", style="Hint.TLabel").pack(side=tk.LEFT)

        ttk.Label(
            run_frame,
            text="FAILSAFE: przesun kursor do lewego gornego rogu, aby awaryjnie zatrzymac input.",
            style="Hint.TLabel",
        ).grid(row=3, column=0, columnspan=2, sticky=tk.W, pady=(4, 0))
        self._refresh_window_matches(log=False, select_first=False)
        self._update_region_summary()
        self._load_minimap_settings()
        self._load_player_anchor_settings()
        self._load_proximity_combat_settings()
        self._load_auto_respawn_settings()
        self._load_hp_potion_settings()
        self._load_auto_keys_settings()

    def _build_simple_tab(self) -> None:
        intro = ttk.LabelFrame(self.simple_tab, text="Simple Bot", style="Section.TLabelframe", padding=10)
        intro.pack(fill=tk.X, pady=(0, 10))
        ttk.Label(
            intro,
            text=(
                "Prosty tryb: postac chodzi tylko przod/tyl. "
                "Gdy znajdzie moba, zatrzymuje ruch i atakuje."
            ),
            style="Body.TLabel",
        ).pack(anchor=tk.W)
        ttk.Label(
            intro,
            text="Wybierz okno i region w zakladce Bot - Simple Bot uzywa tych samych ustawien.",
            style="Hint.TLabel",
        ).pack(anchor=tk.W, pady=(4, 0))

        settings = ttk.LabelFrame(self.simple_tab, text="Settings", style="Section.TLabelframe", padding=10)
        settings.pack(fill=tk.X, pady=(0, 10))
        settings.columnconfigure(1, weight=1)

        ttk.Label(settings, text="Forward key:", style="Body.TLabel").grid(row=0, column=0, sticky=tk.W, pady=3)
        simple_forward_entry = ttk.Entry(settings, textvariable=self.simple_forward_key_var, width=8)
        simple_forward_entry.grid(row=0, column=1, sticky=tk.W, pady=3)
        simple_forward_entry.bind("<FocusOut>", lambda _e: self._save_simple_bot_settings(log=False))
        simple_forward_entry.bind("<Return>", lambda _e: self._save_simple_bot_settings(log=False))
        self.input_entries.append(simple_forward_entry)

        ttk.Label(settings, text="Backward key:", style="Body.TLabel").grid(row=1, column=0, sticky=tk.W, pady=3)
        simple_backward_entry = ttk.Entry(settings, textvariable=self.simple_backward_key_var, width=8)
        simple_backward_entry.grid(row=1, column=1, sticky=tk.W, pady=3)
        simple_backward_entry.bind("<FocusOut>", lambda _e: self._save_simple_bot_settings(log=False))
        simple_backward_entry.bind("<Return>", lambda _e: self._save_simple_bot_settings(log=False))
        self.input_entries.append(simple_backward_entry)

        ttk.Label(settings, text="Move hold (s):", style="Body.TLabel").grid(row=2, column=0, sticky=tk.W, pady=3)
        simple_hold_entry = ttk.Entry(settings, textvariable=self.simple_move_hold_var, width=8)
        simple_hold_entry.grid(row=2, column=1, sticky=tk.W, pady=3)
        simple_hold_entry.bind("<FocusOut>", lambda _e: self._save_simple_bot_settings(log=False))
        simple_hold_entry.bind("<Return>", lambda _e: self._save_simple_bot_settings(log=False))
        self.input_entries.append(simple_hold_entry)

        ttk.Label(settings, text="Move pause (s):", style="Body.TLabel").grid(row=3, column=0, sticky=tk.W, pady=3)
        simple_pause_entry = ttk.Entry(settings, textvariable=self.simple_move_pause_var, width=8)
        simple_pause_entry.grid(row=3, column=1, sticky=tk.W, pady=3)
        simple_pause_entry.bind("<FocusOut>", lambda _e: self._save_simple_bot_settings(log=False))
        simple_pause_entry.bind("<Return>", lambda _e: self._save_simple_bot_settings(log=False))
        self.input_entries.append(simple_pause_entry)

        ttk.Label(settings, text="Lost target timeout (s):", style="Body.TLabel").grid(row=4, column=0, sticky=tk.W, pady=3)
        simple_lost_entry = ttk.Entry(settings, textvariable=self.simple_lost_timeout_var, width=8)
        simple_lost_entry.grid(row=4, column=1, sticky=tk.W, pady=3)
        simple_lost_entry.bind("<FocusOut>", lambda _e: self._save_simple_bot_settings(log=False))
        simple_lost_entry.bind("<Return>", lambda _e: self._save_simple_bot_settings(log=False))
        self.input_entries.append(simple_lost_entry)

        ttk.Checkbutton(
            settings,
            text="Klikaj target po wykryciu",
            variable=self.simple_click_on_detect_var,
            command=lambda: self._save_simple_bot_settings(log=False),
        ).grid(row=5, column=0, columnspan=2, sticky=tk.W, pady=(6, 0))

        self.simple_preview_check = ttk.Checkbutton(
            settings,
            text="Preview window (Simple Bot)",
            variable=self.simple_preview_var,
            command=lambda: self._save_simple_bot_settings(log=False),
        )
        self.simple_preview_check.grid(row=6, column=0, columnspan=2, sticky=tk.W, pady=(4, 0))

        run_frame = ttk.LabelFrame(self.simple_tab, text="Run", style="Section.TLabelframe", padding=10)
        run_frame.pack(fill=tk.X)
        buttons = ttk.Frame(run_frame, style="Panel.TFrame")
        buttons.pack(fill=tk.X)

        self.simple_start_btn = ttk.Button(
            buttons,
            text="Start simple bot",
            style="Primary.TButton",
            command=self.start_simple_bot,
        )
        self.simple_start_btn.pack(side=tk.LEFT, padx=(0, 8))
        self.simple_stop_btn = ttk.Button(
            buttons,
            text="Stop bot",
            style="Danger.TButton",
            command=self.stop_bot,
            state=tk.DISABLED,
        )
        self.simple_stop_btn.pack(side=tk.LEFT)

        ttk.Label(
            run_frame,
            text="To uruchamia bot_simple.py i wspolny status RUNNING.",
            style="Hint.TLabel",
        ).pack(anchor=tk.W, pady=(8, 0))

        self._load_simple_bot_settings()

    def _load_simple_bot_settings(self) -> None:
        config = self._read_config()
        simple = config.get("simple_bot")
        if not isinstance(simple, dict):
            simple = {}
        self.simple_forward_key_var.set(str(simple.get("forward_key", "w")).strip() or "w")
        self.simple_backward_key_var.set(str(simple.get("backward_key", "s")).strip() or "s")
        try:
            move_hold_s = float(simple.get("move_hold_s", 0.60))
        except (TypeError, ValueError):
            move_hold_s = 0.60
        try:
            move_pause_s = float(simple.get("move_pause_s", 0.08))
        except (TypeError, ValueError):
            move_pause_s = 0.08
        try:
            lost_timeout_s = float(simple.get("lost_target_timeout_s", 0.45))
        except (TypeError, ValueError):
            lost_timeout_s = 0.45
        self.simple_move_hold_var.set(f"{max(0.05, move_hold_s):.2f}")
        self.simple_move_pause_var.set(f"{max(0.0, move_pause_s):.2f}")
        self.simple_lost_timeout_var.set(f"{max(0.1, lost_timeout_s):.2f}")
        self.simple_click_on_detect_var.set(bool(simple.get("click_on_detect", True)))
        self.simple_preview_var.set(bool(simple.get("preview", False)))

    def _save_simple_bot_settings(self, *, log: bool = True) -> bool:
        forward_key = self.simple_forward_key_var.get().strip() or "w"
        backward_key = self.simple_backward_key_var.get().strip() or "s"
        move_hold_s = self.get_float(self.simple_move_hold_var, "simple move hold", minimum=0.05)
        move_pause_s = self.get_float(self.simple_move_pause_var, "simple move pause", minimum=0.0)
        lost_timeout_s = self.get_float(self.simple_lost_timeout_var, "simple lost timeout", minimum=0.1)
        if move_hold_s is None or move_pause_s is None or lost_timeout_s is None:
            return False
        config = self._read_config()
        simple = config.get("simple_bot")
        if not isinstance(simple, dict):
            simple = {}
        simple["forward_key"] = forward_key
        simple["backward_key"] = backward_key
        simple["move_hold_s"] = float(move_hold_s)
        simple["move_pause_s"] = float(move_pause_s)
        simple["lost_target_timeout_s"] = float(lost_timeout_s)
        simple["click_on_detect"] = bool(self.simple_click_on_detect_var.get())
        simple["preview"] = bool(self.simple_preview_var.get())
        config["simple_bot"] = simple
        self._write_config(config)
        if log:
            self.append_log(
                "[UI] Simple bot settings zapisane: "
                f"keys={forward_key}/{backward_key} hold={move_hold_s:.2f}s "
                f"pause={move_pause_s:.2f}s lost={lost_timeout_s:.2f}s "
                f"click={'on' if bool(self.simple_click_on_detect_var.get()) else 'off'} "
                f"preview={'on' if bool(self.simple_preview_var.get()) else 'off'}."
            )
        return True

    def _build_targets_tab(self) -> None:
        # --- Category sub-notebook (top, expandable) ---
        list_frame = ttk.LabelFrame(self.targets_tab, text="Targets", style="Section.TLabelframe", padding=(10, 6))
        list_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 8))

        cat_nb = ttk.Notebook(list_frame)
        cat_nb.pack(fill=tk.BOTH, expand=True)

        for cat in CATEGORIES:
            cat_tab = ttk.Frame(cat_nb, style="Panel.TFrame")
            cat_tab.columnconfigure(0, weight=1)
            cat_tab.rowconfigure(0, weight=1)
            cat_nb.add(cat_tab, text=f"  {CATEGORY_LABELS[cat]}  ")

            columns = ("name", "file", "threshold")
            tree = ttk.Treeview(cat_tab, columns=columns, show="tree headings", height=5)
            tree.heading("#0", text="")
            tree.column("#0", width=44, minwidth=44, stretch=False, anchor=tk.CENTER)
            tree.heading("name", text="Name")
            tree.heading("file", text="Screeny")
            tree.heading("threshold", text="Threshold")
            tree.column("name", width=140, anchor=tk.W)
            tree.column("file", width=260, anchor=tk.W)
            tree.column("threshold", width=100, anchor=tk.CENTER)
            tree.grid(row=0, column=0, sticky=tk.NSEW)
            sb = ttk.Scrollbar(cat_tab, orient=tk.VERTICAL, command=tree.yview)
            sb.grid(row=0, column=1, sticky=tk.NS)
            tree.configure(yscrollcommand=sb.set)
            tree.bind("<<TreeviewSelect>>", self._on_target_selected)
            tree.bind("<Double-1>", self._on_target_double_click)
            self.category_trees[cat] = tree

        # --- Action buttons ---
        actions_frame = ttk.Frame(self.targets_tab, style="App.TFrame")
        actions_frame.pack(fill=tk.X, pady=(6, 0))
        ttk.Button(
            actions_frame, text="+ Nowy target", style="Primary.TButton",
            command=lambda: self._open_target_editor(None),
        ).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(
            actions_frame, text="Edytuj zaznaczony", style="Accent.TButton",
            command=self._on_edit_selected,
        ).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(
            actions_frame, text="Usuń", style="Danger.TButton",
            command=self._handle_remove_target,
        ).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(
            actions_frame, text="Odśwież", style="Secondary.TButton",
            command=self._refresh_targets_list,
        ).pack(side=tk.LEFT)
        ttk.Label(
            actions_frame,
            text="  Dwuklik otwiera edytor  |  Dwuklik na Threshold edytuje wartość bezpośrednio",
            style="Hint.TLabel",
        ).pack(side=tk.LEFT, padx=(12, 0))

        self._refresh_targets_list()

    def _read_config(self) -> dict[str, Any]:
        return load_config(self.config_path)

    def _write_config(self, config: dict[str, Any]) -> None:
        self.config_path.write_text(
            json.dumps(config, indent=2, ensure_ascii=True),
            encoding="utf-8",
        )

    def _parse_threshold(self) -> float | None:
        value = self.target_threshold_var.get().strip()
        try:
            parsed = float(value)
        except ValueError:
            self.append_log("[UI] Threshold musi byc liczba.")
            return None
        return max(0.0, min(1.0, parsed))

    def _refresh_targets_list(self, select_index: int | None = None) -> None:
        if not self.category_trees:
            return
        config = self._read_config()
        targets = config.get("targets", [])
        if not isinstance(targets, list):
            targets = []
        self.targets_cache = targets
        for tree in self.category_trees.values():
            tree.delete(*tree.get_children())
        self._target_thumbnails.clear()
        for index, target in enumerate(targets):
            name = str(target.get("name", f"target_{index}"))
            cat = str(target.get("category", "metin"))
            if cat not in self.category_trees:
                cat = "metin"
            files_value = target.get("files")
            if isinstance(files_value, list) and files_value:
                file_path = ";".join(str(entry) for entry in files_value)
                skin_count = len(files_value)
            else:
                file_path = str(target.get("file", ""))
                skin_count = 1 if file_path else 0
            threshold = target.get("threshold")
            threshold_text = f"{float(threshold):.3f}" if isinstance(threshold, (int, float)) else str(threshold)
            file_display = f"[{skin_count} screen{'y' if skin_count != 1 else ''}]  {file_path}" if skin_count else "(brak screenów)"
            thumb = self._load_thumbnail_for_target(target)
            self._target_thumbnails.append(thumb)
            self.category_trees[cat].insert(
                "", "end", iid=str(index), image=thumb or "", text="",
                values=(name, file_display, threshold_text),
            )
        if select_index is not None and 0 <= select_index < len(self.targets_cache):
            target = self.targets_cache[select_index]
            cat = str(target.get("category", "metin"))
            if cat not in self.category_trees:
                cat = "metin"
            tree = self.category_trees[cat]
            tree.selection_set(str(select_index))
            tree.see(str(select_index))
            self.target_selected_index = select_index
            self.target_name_var.set(str(target.get("name", "")))
            cat_val = str(target.get("category", "metin"))
            self.target_category_var.set(cat_val if cat_val in CATEGORIES else "metin")
            files_value = target.get("files")
            if isinstance(files_value, list):
                self.target_file_var.set(";".join(str(e) for e in files_value))
            else:
                self.target_file_var.set(str(target.get("file", "")))
            threshold = target.get("threshold")
            self.target_threshold_var.set(str(threshold if threshold is not None else "0.85"))
            self.target_icon_var.set(str(target.get("icon", "")))
            self._update_target_preview(target)
        else:
            self.target_selected_index = None
            self._clear_target_fields()
        self._refresh_target_filter_list()
        self._refresh_item_picker_list()
        self._load_detection_settings()
        self._load_item_picker_settings()

    def _collect_target_files(self) -> list[str] | None:
        raw = self.target_file_var.get().strip()
        if not raw:
            return None
        entries = [entry.strip() for entry in raw.replace(",", ";").split(";") if entry.strip()]
        return entries if entries else None

    def _get_active_targets(self) -> list[str]:
        config = self._read_config()
        detection = config.get("detection", {})
        active = detection.get("active_targets")
        if not isinstance(active, list):
            return []
        return [str(entry).strip() for entry in active if isinstance(entry, str) and entry.strip()]

    def _get_active_items(self) -> list[str]:
        config = self._read_config()
        detection = config.get("detection", {})
        active = detection.get("active_items")
        if not isinstance(active, list):
            return []
        return [str(entry).strip() for entry in active if isinstance(entry, str) and entry.strip()]

    def _attach_canvas_scroll(self, widget: tk.Widget, canvas: tk.Canvas) -> None:
        """Bind MouseWheel on widget Enter/Leave so scrolling works even over child widgets."""
        def _bind(_e: tk.Event, c: tk.Canvas = canvas) -> None:
            self.root.bind_all("<MouseWheel>", lambda ev, _c=c: _c.yview_scroll(int(-getattr(ev, "delta", 0) / 120), "units") if getattr(ev, "delta", 0) else None)
        def _unbind(_e: tk.Event) -> None:
            self.root.unbind_all("<MouseWheel>")
        widget.bind("<Enter>", _bind)
        widget.bind("<Leave>", _unbind)

    def _refresh_target_filter_list(self) -> None:
        if not self.target_filter_frames:
            return
        for frame in self.target_filter_frames.values():
            for widget in frame.winfo_children():
                widget.destroy()
        self.target_filter_vars.clear()
        self._filter_icon_refs.clear()
        active = set(self._get_active_targets())
        for idx, target in enumerate(self.targets_cache):
            name = str(target.get("name", f"target_{idx}"))
            cat = str(target.get("category", "metin"))
            if cat not in self.target_filter_frames:
                continue
            frame = self.target_filter_frames[cat]
            fcanvas = self.target_filter_canvases.get(cat)
            var = tk.BooleanVar(value=(name in active))
            row = ttk.Frame(frame, style="Panel.TFrame")
            row.pack(anchor=tk.W, pady=1, padx=2, fill=tk.X)
            icon_photo = self._load_thumbnail_for_target(target, size=(24, 24))
            self._filter_icon_refs.append(icon_photo)
            if icon_photo is not None:
                lbl = tk.Label(row, image=icon_photo, background=self.palette["panel"],
                         borderwidth=0)
                lbl.pack(side=tk.LEFT, padx=(0, 4))
            else:
                lbl = tk.Label(row, text="  ", background=self.palette["panel"],
                         width=3, borderwidth=0)
                lbl.pack(side=tk.LEFT)
            chk = ttk.Checkbutton(row, text=name, variable=var,
                                  command=lambda n=name, v=var: self._on_filter_toggle(n, v))
            chk.pack(side=tk.LEFT, anchor=tk.W)
            self.target_filter_vars[name] = var
            if fcanvas is not None:
                for w in (row, lbl, chk):
                    self._attach_canvas_scroll(w, fcanvas)

    def _refresh_item_picker_list(self) -> None:
        frame = self.item_filter_frame
        if frame is None:
            return
        for widget in frame.winfo_children():
            widget.destroy()
        self.item_filter_vars.clear()
        active_items = set(self._get_active_items())
        item_targets = [
            target
            for target in self.targets_cache
            if str(target.get("category", "metin")) == ITEM_CATEGORY
        ]
        if not item_targets:
            ttk.Label(frame, text="Brak targetów typu item.", style="Hint.TLabel").pack(anchor=tk.W, pady=(2, 0))
            return
        for idx, target in enumerate(item_targets):
            name = str(target.get("name", f"item_{idx}"))
            var = tk.BooleanVar(value=(name in active_items))
            row = ttk.Frame(frame, style="Panel.TFrame")
            row.pack(anchor=tk.W, fill=tk.X, pady=1, padx=2)
            icon_photo = self._load_thumbnail_for_target(target, size=(24, 24))
            self._filter_icon_refs.append(icon_photo)
            if icon_photo is not None:
                tk.Label(row, image=icon_photo, background=self.palette["panel"], borderwidth=0).pack(
                    side=tk.LEFT, padx=(0, 4)
                )
            chk = ttk.Checkbutton(
                row,
                text=name,
                variable=var,
                command=lambda n=name, v=var: self._on_item_filter_toggle(n, v),
            )
            chk.pack(side=tk.LEFT, anchor=tk.W)
            self.item_filter_vars[name] = var

    def _on_item_filter_toggle(self, name: str, var: tk.BooleanVar) -> None:
        names = [n for n, v in self.item_filter_vars.items() if v.get()]
        config = self._read_config()
        detection = config.get("detection")
        if not isinstance(detection, dict):
            detection = {}
        detection["active_items"] = names
        config["detection"] = detection
        self._write_config(config)
        state = "wl." if var.get() else "wyl."
        summary = ", ".join(names) if names else "wszystkie itemy"
        self.append_log(f"[UI] Item filter {name}: {state}  Aktywne: {summary}.")

    def _load_detection_settings(self) -> None:
        config = self._read_config()
        detection = config.get("detection")
        if not isinstance(detection, dict):
            detection = {}
        show_only = bool(detection.get("show_only_best", False))
        self.show_only_best_var.set(show_only)

    def _load_item_picker_settings(self) -> None:
        config = self._read_config()
        picker = config.get("item_picker")
        if not isinstance(picker, dict):
            picker = {}
        self.item_picker_enabled_var.set(bool(picker.get("enabled", True)))
        self.item_pick_with_key_z_var.set(bool(picker.get("pick_with_key_z", False)))
        try:
            interval = max(0.0, float(picker.get("pick_interval_s", 0.25)))
        except (TypeError, ValueError):
            interval = 0.25
        self.item_pick_interval_var.set(f"{interval:.2f}")

    def _save_item_picker_settings(self) -> None:
        interval = self.get_float(self.item_pick_interval_var, "item pick interval", minimum=0.0)
        if interval is None:
            return
        config = self._read_config()
        picker = config.get("item_picker")
        if not isinstance(picker, dict):
            picker = {}
        picker["enabled"] = bool(self.item_picker_enabled_var.get())
        picker["pick_with_key_z"] = bool(self.item_pick_with_key_z_var.get())
        picker["pick_interval_s"] = float(interval)
        config["item_picker"] = picker
        self._write_config(config)
        state = "on" if picker["enabled"] else "off"
        mode = "key_z" if picker["pick_with_key_z"] else "mouse_click"
        self.append_log(f"[UI] Item picker: {state}, mode={mode}, interval={float(interval):.2f}s.")

    def _load_auto_respawn_settings(self) -> None:
        config = self._read_config()
        respawn = config.get("auto_respawn")
        if not isinstance(respawn, dict):
            respawn = {}
        self.auto_respawn_enabled_var.set(bool(respawn.get("enabled", False)))
        self.auto_respawn_file_var.set(str(respawn.get("file", "")).strip())
        try:
            threshold = max(0.0, min(1.0, float(respawn.get("threshold", 0.82))))
        except (TypeError, ValueError):
            threshold = 0.82
        self.auto_respawn_threshold_var.set(f"{threshold:.2f}")
        try:
            click_delay = max(0.0, float(respawn.get("click_delay_s", 0.40)))
        except (TypeError, ValueError):
            click_delay = 0.40
        self.auto_respawn_click_delay_var.set(f"{click_delay:.2f}")
        try:
            post_pause = max(0.0, float(respawn.get("post_respawn_pause_s", 1.60)))
        except (TypeError, ValueError):
            post_pause = 1.60
        self.auto_respawn_post_pause_var.set(f"{post_pause:.2f}")

    def _save_auto_respawn_settings(self) -> None:
        threshold_raw = self.auto_respawn_threshold_var.get().strip()
        try:
            threshold = max(0.0, min(1.0, float(threshold_raw)))
        except ValueError:
            self.append_log(f"[UI] Invalid float for auto respawn threshold: '{threshold_raw}'")
            return
        click_delay = self.get_float(self.auto_respawn_click_delay_var, "auto respawn click delay", minimum=0.0)
        if click_delay is None:
            return
        post_pause = self.get_float(self.auto_respawn_post_pause_var, "auto respawn post pause", minimum=0.0)
        if post_pause is None:
            return
        config = self._read_config()
        respawn = config.get("auto_respawn")
        if not isinstance(respawn, dict):
            respawn = {}
        respawn["enabled"] = bool(self.auto_respawn_enabled_var.get())
        respawn["file"] = self.auto_respawn_file_var.get().strip()
        respawn["threshold"] = float(threshold)
        respawn["click_delay_s"] = float(click_delay)
        respawn["post_respawn_pause_s"] = float(post_pause)
        config["auto_respawn"] = respawn
        self._write_config(config)
        state = "on" if respawn["enabled"] else "off"
        self.append_log(
            "[UI] Auto respawn: "
            f"{state}, threshold={float(threshold):.2f}, click_delay={float(click_delay):.2f}s, "
            f"pause={float(post_pause):.2f}s."
        )

    def _pick_auto_respawn_file(self) -> None:
        file_path = filedialog.askopenfilename(
            title="Wybierz screen respawnu",
            filetypes=[("Image files", "*.png *.jpg *.jpeg *.bmp *.gif")],
        )
        if not file_path:
            return
        src = Path(file_path)
        dest = self.respawn_templates_dir / src.name
        counter = 1
        while dest.exists():
            dest = self.respawn_templates_dir / f"{src.stem}_{counter}{src.suffix}"
            counter += 1
        try:
            shutil.copy(src, dest)
        except OSError as exc:
            messagebox.showerror("Błąd kopiowania", f"Nie udało się skopiować pliku: {exc}")
            return
        rel_path = os.path.relpath(dest, self.project_dir)
        self.auto_respawn_file_var.set(rel_path)
        self._save_auto_respawn_settings()
        self.append_log(f"[UI] Auto respawn template: {rel_path}")

    def _on_filter_toggle(self, name: str, var: tk.BooleanVar) -> None:
        names = [n for n, v in self.target_filter_vars.items() if v.get()]
        config = self._read_config()
        detection = config.get("detection")
        if not isinstance(detection, dict):
            detection = {}
        detection["active_targets"] = names
        config["detection"] = detection
        self._write_config(config)
        state = "wl." if var.get() else "wyl."
        summary = ", ".join(names) if names else "wszystkie"
        self.append_log(f"[UI] Filter {name}: {state}  Aktywne: {summary}.")

    def _save_target_filter(self) -> None:
        self._on_filter_toggle("", tk.BooleanVar())

    def _save_show_only_best(self) -> None:
        config = self._read_config()
        detection = config.get("detection")
        if not isinstance(detection, dict):
            detection = {}
        detection["show_only_best"] = bool(self.show_only_best_var.get())
        config["detection"] = detection
        self._write_config(config)
        state = "tylko najlepsze" if detection["show_only_best"] else "wszystkie"
        self.append_log(f"[UI] Pokazuj: {state} dopasowania.")

    def _clear_target_fields(self) -> None:
        self.target_name_var.set("")
        self.target_file_var.set("")
        self.target_icon_var.set("")
        self.target_threshold_var.set("0.85")
        self.target_category_var.set("metin")
        self.target_selected_index = None
        self._update_target_preview(None)

    def _on_target_selected(self, event: tk.Event | None = None) -> None:
        tree = event.widget if event else None
        if not isinstance(tree, ttk.Treeview):
            return
        selection = tree.selection()
        if not selection:
            self.target_selected_index = None
            return
        try:
            index = int(selection[0])
        except ValueError:
            return
        if index < 0 or index >= len(self.targets_cache):
            self.target_selected_index = None
            return
        self.target_selected_index = index

    def _on_target_double_click(self, event: tk.Event) -> None:
        tree = event.widget
        if not isinstance(tree, ttk.Treeview):
            return
        col = tree.identify_column(event.x)
        row_id = tree.identify_row(event.y)
        if not row_id:
            return
        if col == "#3":  # threshold column
            self._inline_edit_threshold(tree, row_id)
            return
        selection = tree.selection()
        if not selection:
            return
        try:
            index = int(selection[0])
        except ValueError:
            return
        self._open_target_editor(index)

    def _inline_edit_threshold(self, tree: ttk.Treeview, row_id: str) -> None:
        try:
            index = int(row_id)
        except ValueError:
            return
        bbox = tree.bbox(row_id, "#3")
        if not bbox:
            return
        x, y, w, h = bbox
        current = tree.set(row_id, "threshold")
        var = tk.StringVar(value=current)
        p = self.palette
        entry = tk.Entry(
            tree, textvariable=var, justify="center",
            bg=p.get("accent", "#0d6efd"), fg=p.get("bg", "#0d1117"),
            insertbackground=p.get("bg", "#0d1117"),
            relief="flat", highlightthickness=1,
            highlightcolor=p.get("accent", "#0d6efd"),
            font=("Segoe UI", 9, "bold"),
        )
        entry.place(x=x, y=y, width=w, height=h)
        entry.focus_set()
        entry.select_range(0, tk.END)
        committed = [False]

        def _commit(_event=None) -> None:
            if committed[0]:
                return
            committed[0] = True
            entry.destroy()
            val_str = var.get().strip()
            try:
                new_val = round(max(0.0, min(1.0, float(val_str))), 3)
            except ValueError:
                return
            config = self._read_config()
            targets = config.get("targets", [])
            if index < len(targets):
                targets[index]["threshold"] = new_val
                config["targets"] = targets
                self._write_config(config)
                if index < len(self.targets_cache):
                    self.targets_cache[index]["threshold"] = new_val
                tree.set(row_id, "threshold", f"{new_val:.3f}")
                self.append_log(f"[UI] Threshold '{targets[index].get('name', '')}' -> {new_val:.3f}")

        def _cancel(_event=None) -> None:
            committed[0] = True
            entry.destroy()

        entry.bind("<Return>", _commit)
        entry.bind("<Escape>", _cancel)
        entry.bind("<FocusOut>", _commit)

    def _on_edit_selected(self) -> None:
        if self.target_selected_index is not None:
            self._open_target_editor(self.target_selected_index)
        else:
            self.append_log("[UI] Wybierz target do edycji.")

    def _open_target_editor(self, index: int | None = None) -> None:
        # Bring existing editor to front if open
        if self._editor_window is not None:
            try:
                self._editor_window.lift()
                self._editor_window.focus_force()
                return
            except tk.TclError:
                self._editor_window = None

        edit_mode = index is not None and 0 <= index < len(self.targets_cache)

        win = tk.Toplevel(self.root)
        self._editor_window = win
        win.title("Edytuj target" if edit_mode else "Nowy target")
        win.geometry("760x580")
        win.configure(bg=self.palette["panel"])
        win.transient(self.root)
        win.resizable(True, True)
        win.minsize(620, 460)

        _traces_registered = [False]

        def _on_editor_close() -> None:
            if _traces_registered[0]:
                try:
                    self.target_file_var.trace_remove("write", trace_file)
                    self.target_icon_var.trace_remove("write", trace_icon)
                except Exception:
                    pass
            self._editor_window = None
            self._preview_label = None
            win.destroy()

        win.protocol("WM_DELETE_WINDOW", _on_editor_close)

        # Pre-fill vars
        if edit_mode:
            target = self.targets_cache[index]
            self.target_name_var.set(str(target.get("name", "")))
            cat_val = str(target.get("category", "metin"))
            self.target_category_var.set(cat_val if cat_val in CATEGORIES else "metin")
            files_value = target.get("files")
            if isinstance(files_value, list):
                self.target_file_var.set(";".join(str(e) for e in files_value))
            else:
                self.target_file_var.set(str(target.get("file", "")))
            thr = target.get("threshold")
            self.target_threshold_var.set(str(thr if thr is not None else "0.85"))
            self.target_icon_var.set(str(target.get("icon", "")))
        else:
            self.target_name_var.set("")
            self.target_file_var.set("")
            self.target_icon_var.set("")
            self.target_threshold_var.set("0.85")
            self.target_category_var.set("metin")

        p = self.palette

        # Header
        header = ttk.Frame(win, style="Panel.TFrame", padding=(16, 10, 16, 6))
        header.pack(fill=tk.X)
        ttk.Label(
            header,
            text="Edytuj target" if edit_mode else "Nowy target",
            style="Title.TLabel",
        ).pack(anchor=tk.W)
        ttk.Separator(win, orient=tk.HORIZONTAL).pack(fill=tk.X)

        # Content wrapper
        content = ttk.Frame(win, style="Panel.TFrame")
        content.pack(fill=tk.BOTH, expand=True)
        content.rowconfigure(2, weight=1)
        content.columnconfigure(0, weight=1)

        # === TOP: compact form ===
        form = ttk.Frame(content, style="Panel.TFrame", padding=(16, 10, 16, 4))
        form.grid(row=0, column=0, sticky=tk.EW)
        form.columnconfigure(1, weight=1)
        form.columnconfigure(2, weight=0)

        ttk.Label(form, text="Name", style="Body.TLabel").grid(row=0, column=0, sticky=tk.W)
        ttk.Entry(form, textvariable=self.target_name_var).grid(
            row=0, column=1, columnspan=2, sticky=tk.EW, padx=(8, 0), pady=(0, 5))

        ttk.Label(form, text="Screeny", style="Body.TLabel").grid(row=1, column=0, sticky=tk.W)
        ttk.Entry(form, textvariable=self.target_file_var).grid(
            row=1, column=1, sticky=tk.EW, padx=(8, 0), pady=(0, 5))
        ttk.Button(form, text="Dodaj...", style="Secondary.TButton",
                   command=self._import_target_file).grid(
            row=1, column=2, sticky=tk.W, padx=(6, 0), pady=(0, 5))

        ttk.Label(form, text="Ikonka", style="Body.TLabel").grid(row=2, column=0, sticky=tk.W)
        ttk.Entry(form, textvariable=self.target_icon_var).grid(
            row=2, column=1, sticky=tk.EW, padx=(8, 0), pady=(0, 5))
        ttk.Button(form, text="Wybierz...", style="Secondary.TButton",
                   command=self._import_target_icon).grid(
            row=2, column=2, sticky=tk.W, padx=(6, 0), pady=(0, 5))

        ttk.Label(form, text="Threshold", style="Body.TLabel").grid(row=3, column=0, sticky=tk.W)
        ttk.Entry(form, textvariable=self.target_threshold_var).grid(
            row=3, column=1, columnspan=2, sticky=tk.EW, padx=(8, 0), pady=(0, 5))

        cat_row = ttk.Frame(form, style="Panel.TFrame")
        cat_row.grid(row=4, column=0, columnspan=3, sticky=tk.W, pady=(0, 2))
        ttk.Label(cat_row, text="Kategoria:", style="Body.TLabel").pack(side=tk.LEFT)
        for cat in CATEGORIES:
            ttk.Radiobutton(
                cat_row, text=CATEGORY_LABELS[cat],
                variable=self.target_category_var, value=cat,
            ).pack(side=tk.LEFT, padx=(10, 0))

        ttk.Label(form, text="Ikonka — tylko do wyswietlania, nie do rozpoznawania.",
                  style="Hint.TLabel").grid(row=5, column=0, columnspan=3, sticky=tk.W)

        ttk.Separator(content, orient=tk.HORIZONTAL).grid(row=1, column=0, sticky=tk.EW, pady=(0, 0))

        # === BOTTOM: two side-by-side large previews (fill all remaining space) ===
        prev_row = ttk.Frame(content, style="Panel.TFrame", padding=(16, 8, 16, 4))
        prev_row.grid(row=2, column=0, sticky=tk.NSEW)
        prev_row.columnconfigure(0, weight=1)
        prev_row.columnconfigure(1, weight=1)
        prev_row.rowconfigure(0, weight=1)

        _PREV_SIZE = (320, 240)
        _icon_photo_ref: list[Any] = [None]

        # --- Podgląd ikonki ---
        icon_frame = ttk.LabelFrame(prev_row, text="Podglad ikonki", style="Section.TLabelframe", padding=6)
        icon_frame.grid(row=0, column=0, sticky=tk.NSEW, padx=(0, 6))
        icon_lbl = tk.Label(
            icon_frame, text="—",
            background=p["panel_alt"], foreground=p["muted"],
            font=("Segoe UI", 11), relief=tk.FLAT, anchor=tk.CENTER,
        )
        icon_lbl.pack(fill=tk.BOTH, expand=True)
        icon_info_var = tk.StringVar(value="")

        # --- Podgląd screena ---
        screen_frame = ttk.LabelFrame(prev_row, text="Podglad screena", style="Section.TLabelframe", padding=6)
        screen_frame.grid(row=0, column=1, sticky=tk.NSEW, padx=(6, 0))
        screen_lbl = tk.Label(
            screen_frame, text="—",
            background=p["panel_alt"], foreground=p["muted"],
            font=("Segoe UI", 11), relief=tk.FLAT, anchor=tk.CENTER,
        )
        screen_lbl.pack(fill=tk.BOTH, expand=True)
        screen_info_var = tk.StringVar(value="")

        # Wire screen preview to class-level vars (used by _update_target_preview)
        self._preview_label = screen_lbl
        self._preview_info_var = screen_info_var
        self._preview_photo = None

        def _update_icon_lbl(path_str: str) -> None:
            path_str = path_str.strip()
            if not path_str or not _PIL_AVAILABLE:
                icon_lbl.configure(image="", text="—")
                _icon_photo_ref[0] = None
                icon_info_var.set("")
                return
            path = Path(path_str)
            if not path.is_absolute():
                path = self.project_dir / path
            if not path.exists():
                icon_lbl.configure(image="", text="brak pliku")
                _icon_photo_ref[0] = None
                icon_info_var.set("")
                return
            try:
                from PIL import Image as PILImage, ImageTk
                img = PILImage.open(path).convert("RGBA")
                img.thumbnail(_PREV_SIZE, PILImage.LANCZOS)
                _icon_photo_ref[0] = ImageTk.PhotoImage(img)
                icon_lbl.configure(image=_icon_photo_ref[0], text="")
                icon_info_var.set(path.name)
            except Exception:
                icon_lbl.configure(image="", text="błąd")
                _icon_photo_ref[0] = None

        def _on_file_var_change(*_args: Any) -> None:
            raw = self.target_file_var.get().strip()
            first = raw.split(";")[0].strip() if raw else ""
            # Use a minimal fake target to reuse _update_target_preview
            fake: dict[str, Any] = {"files": [first]} if first else {}
            self._update_target_preview(fake if first else None)

        def _on_icon_var_change(*_args: Any) -> None:
            _update_icon_lbl(self.target_icon_var.get())

        trace_file = self.target_file_var.trace_add("write", _on_file_var_change)
        trace_icon = self.target_icon_var.trace_add("write", _on_icon_var_change)
        _traces_registered[0] = True

        # Initial previews
        if edit_mode:
            self._update_target_preview(self.targets_cache[index])
            _update_icon_lbl(self.target_icon_var.get())
        else:
            self._update_target_preview(None)

        # Bottom buttons
        ttk.Separator(win, orient=tk.HORIZONTAL).pack(fill=tk.X)
        btn_row = ttk.Frame(win, style="Panel.TFrame", padding=(16, 8))
        btn_row.pack(fill=tk.X)

        def _save() -> None:
            name = self.target_name_var.get().strip()
            if not name:
                messagebox.showwarning("Błąd", "Nazwa targetu jest wymagana.", parent=win)
                return
            try:
                threshold = max(0.0, min(1.0, float(self.target_threshold_var.get().strip())))
            except ValueError:
                messagebox.showwarning("Błąd", "Threshold musi być liczbą (0.0–1.0).", parent=win)
                return
            files = self._collect_target_files() or []
            category = self.target_category_var.get()
            icon = self.target_icon_var.get().strip()
            cfg = self._read_config()
            targets = cfg.get("targets")
            if not isinstance(targets, list):
                targets = []
            if not edit_mode:
                entry: dict[str, Any] = {"name": name, "files": files, "threshold": threshold, "category": category}
                if icon:
                    entry["icon"] = icon
                targets.append(entry)
                new_idx = len(targets) - 1
                cfg["targets"] = targets
                self._write_config(cfg)
                cat_label = CATEGORY_LABELS.get(category, category)
                self.append_log(f"[UI] Dodano target '{name}' [{cat_label}].")
                _on_editor_close()
                self._refresh_targets_list(select_index=new_idx)
            else:
                if index >= len(targets):
                    self.append_log("[UI] Wybrany target już nie istnieje.")
                    _on_editor_close()
                    self._refresh_targets_list()
                    return
                new_files = self._collect_target_files()
                if new_files is None:
                    ex = targets[index]
                    new_files = ex.get("files") or ([ex["file"]] if "file" in ex else [])
                if not icon:
                    icon = str(targets[index].get("icon", "")).strip()
                updated: dict[str, Any] = {"name": name, "files": new_files, "threshold": threshold, "category": category}
                if icon:
                    updated["icon"] = icon
                targets[index] = updated
                cfg["targets"] = targets
                self._write_config(cfg)
                self.append_log(f"[UI] Zaktualizowano target '{name}'.")
                _on_editor_close()
                self._refresh_targets_list(select_index=index)

        save_label = "Zapisz zmiany" if edit_mode else "Dodaj target"
        ttk.Button(btn_row, text=save_label, style="Primary.TButton", command=_save).pack(
            side=tk.RIGHT, padx=(8, 0))
        ttk.Button(btn_row, text="Zamknij", style="Secondary.TButton", command=_on_editor_close).pack(
            side=tk.RIGHT)

        win.focus_force()

    def _load_thumbnail_for_target(self, target: dict[str, Any], size: tuple[int, int] = (32, 32)) -> Any:
        if not _PIL_AVAILABLE:
            return None
        # Prefer dedicated icon over first recognition screen
        icon_path = str(target.get("icon", "")).strip()
        if icon_path:
            first_file = icon_path
        else:
            files_value = target.get("files")
            if isinstance(files_value, list) and files_value:
                first_file = str(files_value[0])
            else:
                first_file = str(target.get("file", ""))
        if not first_file:
            return None
        path = Path(first_file)
        if not path.is_absolute():
            path = self.project_dir / path
        if not path.exists():
            return None
        try:
            from PIL import Image as PILImage, ImageTk
            img = PILImage.open(path).convert("RGBA")
            img.thumbnail(size, PILImage.LANCZOS)
            bg = PILImage.new("RGBA", size, (33, 38, 45, 255))
            offset = ((size[0] - img.width) // 2, (size[1] - img.height) // 2)
            bg.paste(img, offset, img)
            return ImageTk.PhotoImage(bg)
        except Exception:
            return None

    def _update_target_preview(self, target: dict[str, Any] | None) -> None:
        if self._preview_label is None:
            return
        if target is None:
            self._preview_label.configure(image="", text="—")
            self._preview_photo = None
            self._preview_info_var.set("")
            return

        files_value = target.get("files")
        if isinstance(files_value, list) and files_value:
            first_file = str(files_value[0])
            skin_count = len(files_value)
        else:
            first_file = str(target.get("file", ""))
            skin_count = 1 if first_file else 0

        info = f"{skin_count} screen{'y' if skin_count != 1 else ''}"
        self._preview_info_var.set(info)

        if not first_file:
            self._preview_label.configure(image="", text="brak screenów")
            self._preview_photo = None
            return
        if not _PIL_AVAILABLE:
            self._preview_label.configure(image="", text="PIL niedostępny\n(pip install pillow)")
            self._preview_photo = None
            return

        path = Path(first_file)
        if not path.is_absolute():
            path = self.project_dir / path
        if not path.exists():
            self._preview_label.configure(image="", text="plik nie istnieje")
            self._preview_photo = None
            return

        try:
            from PIL import Image as PILImage, ImageTk
            img = PILImage.open(path).convert("RGBA")
            img.thumbnail((320, 240), PILImage.LANCZOS)
            self._preview_photo = ImageTk.PhotoImage(img)
            self._preview_label.configure(image=self._preview_photo, text="")
            self._preview_info_var.set(f"{info}  ·  {path.name}")
        except Exception:
            self._preview_label.configure(image="", text="błąd podglądu")
            self._preview_photo = None

    def _import_target_file(self) -> None:
        preferred_dir = Path(r"C:\Users\lukas\Desktop\target do metina")
        initial_dir = str(preferred_dir if preferred_dir.exists() else self.project_dir)
        file_paths = filedialog.askopenfilenames(
            title="Wybierz obrazy targetu",
            initialdir=initial_dir,
            filetypes=[("Image files", "*.png *.jpg *.jpeg *.bmp *.gif")],
        )
        if not file_paths:
            return
        rel_paths: list[str] = []
        for file_path in file_paths:
            src = Path(file_path)
            dest = self.templates_dir / src.name
            counter = 1
            while dest.exists():
                dest = self.templates_dir / f"{src.stem}_{counter}{src.suffix}"
                counter += 1
            try:
                shutil.copy(src, dest)
            except OSError as exc:
                messagebox.showerror("Błąd kopiowania", f"Nie udało się skopiować pliku: {exc}")
                continue
            rel_path = os.path.relpath(dest, self.project_dir)
            rel_paths.append(rel_path)
        if not rel_paths:
            return
        existing = self._collect_target_files() or []
        for rel_path in rel_paths:
            if rel_path not in existing:
                existing.append(rel_path)
        self.target_file_var.set(";".join(existing))
        self.append_log(f"[UI] Skopiowano {len(rel_paths)} plików do templates/targets.")

    def _import_target_icon(self) -> None:
        file_path = filedialog.askopenfilename(
            title="Wybierz ikonę targetu",
            filetypes=[("Image files", "*.png *.jpg *.jpeg *.bmp *.gif")],
        )
        if not file_path:
            return
        src = Path(file_path)
        dest = self.templates_dir / src.name
        counter = 1
        while dest.exists():
            dest = self.templates_dir / f"{src.stem}_{counter}{src.suffix}"
            counter += 1
        try:
            shutil.copy(src, dest)
        except OSError as exc:
            messagebox.showerror("Błąd kopiowania", f"Nie udało się skopiować pliku: {exc}")
            return
        rel_path = os.path.relpath(dest, self.project_dir)
        self.target_icon_var.set(rel_path)
        self.append_log(f"[UI] Ikonka ustawiona: {rel_path}")

    # ---- Global hotkey methods ----

    def _load_hotkey_from_config(self) -> None:
        try:
            config = self._read_config()
            hk = config.get("hotkey")
            if isinstance(hk, dict):
                label = str(hk.get("key_name", "F9"))
                vk = int(hk.get("vk_code", 0x78))
                self.hotkey_label_var.set(label)
                self._hotkey_vk = vk
        except Exception:
            pass

    def _save_hotkey_to_config(self, label: str, vk: int) -> None:
        try:
            config = self._read_config()
            config["hotkey"] = {"key_name": label, "vk_code": vk}
            self._write_config(config)
        except Exception:
            pass

    def _capture_hotkey(self) -> None:
        dialog = tk.Toplevel(self.root)
        dialog.title("Ustaw hotkey")
        dialog.geometry("380x170")
        dialog.configure(bg=self.palette["panel"])
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.grab_set()

        p = self.palette
        tk.Label(
            dialog, text="Naciśnij klawisz...",
            background=p["panel"], foreground=p["text"],
            font=("Segoe UI Semibold", 13),
        ).pack(pady=(28, 6))
        tk.Label(
            dialog,
            text="F1–F12, Insert, Delete, Home, End, Page Up/Down,\nPause, Scroll Lock, kl. numeryczna, litery, cyfry",
            background=p["panel"], foreground=p["muted"],
            font=("Segoe UI", 9),
            justify=tk.CENTER,
        ).pack(pady=(0, 14))
        ttk.Button(dialog, text="Anuluj", style="Secondary.TButton", command=dialog.destroy).pack()

        def _on_key(event: tk.Event) -> None:
            keysym = event.keysym
            label: str
            vk: int
            if keysym in _VK_MAP:
                label, vk = _VK_MAP[keysym]
            elif len(keysym) == 1 and keysym.upper().isalpha():
                label = keysym.upper()
                vk = ord(label)
            elif len(keysym) == 1 and keysym.isdigit():
                label = keysym
                vk = ord(keysym)
            else:
                return
            self._hotkey_vk = vk
            self.hotkey_label_var.set(label)
            self._save_hotkey_to_config(label, vk)
            self._start_hotkey_listener()
            self.append_log(f"[UI] Hotkey ustawiony: {label}")
            dialog.destroy()

        dialog.bind("<KeyPress>", _on_key)
        dialog.focus_force()

    def _start_hotkey_listener(self) -> None:
        self._stop_hotkey_listener()
        self._hotkey_stop.clear()
        vk = self._hotkey_vk
        self._hotkey_thread = threading.Thread(
            target=self._hotkey_listener_loop,
            args=(vk,),
            daemon=True,
            name="hotkey-listener",
        )
        self._hotkey_thread.start()

    def _stop_hotkey_listener(self) -> None:
        self._hotkey_stop.set()
        if self._hotkey_thread and self._hotkey_thread.is_alive():
            self._hotkey_thread.join(timeout=1.0)
        self._hotkey_thread = None

    def _hotkey_listener_loop(self, vk: int) -> None:
        try:
            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        except AttributeError:
            return  # non-Windows
        hotkey_id = self._HOTKEY_ID
        register_mod = _MOD_NOREPEAT
        try:
            registered = bool(user32.RegisterHotKey(None, hotkey_id, register_mod, vk))
            if not registered:
                # Fallback for environments where MOD_NOREPEAT is not supported/reliable.
                register_mod = 0
                registered = bool(user32.RegisterHotKey(None, hotkey_id, register_mod, vk))
        except Exception:
            registered = False
        if registered:
            mode = "norepeat" if register_mod == _MOD_NOREPEAT else "basic"
            self.log_queue.put(f"[UI] Hotkey: aktywny (mode={mode}).")
        else:
            self.log_queue.put("[UI] Hotkey: RegisterHotKey nieudany, fallback=GetAsyncKeyState.")
        msg = _MSG()
        last_poll_down = False
        last_toggle_ts = 0.0
        min_toggle_interval_s = 0.28
        while not self._hotkey_stop.is_set():
            triggered = False
            if registered and user32.PeekMessageW(ctypes.byref(msg), None, _WM_HOTKEY, _WM_HOTKEY, 1):
                if msg.message == _WM_HOTKEY:
                    triggered = True
            try:
                key_down = bool(user32.GetAsyncKeyState(vk) & 0x8000)
            except Exception:
                key_down = False
            if key_down and not last_poll_down:
                triggered = True
            last_poll_down = key_down
            if triggered:
                now_ts = time.perf_counter()
                if now_ts - last_toggle_ts >= min_toggle_interval_s:
                    self.log_queue.put("__HOTKEY_TOGGLE__")
                    last_toggle_ts = now_ts
            self._hotkey_stop.wait(0.02)
        if registered:
            try:
                user32.UnregisterHotKey(None, hotkey_id)
            except Exception:
                pass

    def _toggle_bot(self) -> None:
        if self.process and self.process.poll() is None:
            self.stop_bot()
        else:
            self.start_bot()

    def _handle_remove_target(self) -> None:
        index = self.target_selected_index
        if index is None:
            self.append_log("[UI] Wybierz target do usunięcia.")
            return
        config = self._read_config()
        targets = config.get("targets")
        if not isinstance(targets, list) or index >= len(targets):
            self.append_log("[UI] Wybrany target już nie istnieje.")
            self._refresh_targets_list()
            return
        removed = targets.pop(index)
        config["targets"] = targets
        self._write_config(config)
        self.append_log(f"[UI] Usunięto target '{removed.get('name', 'unknown')}'.")
        self._refresh_targets_list()

    def _build_test_tab(self) -> None:
        intro = ttk.LabelFrame(self.test_tab, text="Input Verification", style="Section.TLabelframe", padding=10)
        intro.pack(fill=tk.X, pady=(0, 10))
        ttk.Label(
            intro,
            text="Sprawdz czy skrypt faktycznie wysyla klawisze i klikniecia. "
            "Ustaw opoznienie, przejdz do okna gry i uruchom test.",
            style="Body.TLabel",
        ).pack(anchor=tk.W)

        settings = ttk.LabelFrame(self.test_tab, text="Test Settings", style="Section.TLabelframe", padding=10)
        settings.pack(fill=tk.X)
        settings.columnconfigure(1, weight=1)

        ttk.Label(settings, text="Action", style="Body.TLabel").grid(row=0, column=0, sticky=tk.W)
        self.test_action_combo = ttk.Combobox(
            settings,
            textvariable=self.test_action_var,
            values=("space", "left_click", "right_click"),
            state="readonly",
        )
        self.test_action_combo.grid(row=0, column=1, sticky=tk.EW, padx=(8, 0), pady=(0, 6))

        ttk.Label(settings, text="Start delay (s)", style="Body.TLabel").grid(row=1, column=0, sticky=tk.W)
        self.test_delay_entry = ttk.Entry(settings, textvariable=self.test_delay_var)
        self.test_delay_entry.grid(row=1, column=1, sticky=tk.EW, padx=(8, 0), pady=(0, 6))

        ttk.Label(settings, text="Auto interval (s)", style="Body.TLabel").grid(row=2, column=0, sticky=tk.W)
        self.test_interval_entry = ttk.Entry(settings, textvariable=self.test_interval_var)
        self.test_interval_entry.grid(row=2, column=1, sticky=tk.EW, padx=(8, 0), pady=(0, 8))

        buttons = ttk.Frame(settings, style="Panel.TFrame")
        buttons.grid(row=3, column=0, columnspan=2, sticky=tk.E)

        self.test_once_btn = ttk.Button(buttons, text="Test once", style="Accent.TButton", command=self.run_test_once)
        self.test_once_btn.pack(side=tk.LEFT, padx=(0, 8))
        self.test_start_btn = ttk.Button(buttons, text="Start auto", style="Primary.TButton", command=self.start_test_auto)
        self.test_start_btn.pack(side=tk.LEFT, padx=(0, 8))
        self.test_stop_btn = ttk.Button(
            buttons,
            text="Stop auto",
            style="Danger.TButton",
            command=self.stop_test_auto,
            state=tk.DISABLED,
        )
        self.test_stop_btn.pack(side=tk.LEFT)

        quick = ttk.LabelFrame(self.test_tab, text="Quick Actions", style="Section.TLabelframe", padding=10)
        quick.pack(fill=tk.X, pady=(10, 0))
        quick_buttons = ttk.Frame(quick, style="Panel.TFrame")
        quick_buttons.pack(anchor=tk.W)
        ttk.Button(
            quick_buttons,
            text="Space now",
            style="Secondary.TButton",
            command=lambda: self.run_test_once_with_action("space"),
        ).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(
            quick_buttons,
            text="Left click now",
            style="Secondary.TButton",
            command=lambda: self.run_test_once_with_action("left_click"),
        ).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(
            quick_buttons,
            text="Right click now",
            style="Secondary.TButton",
            command=lambda: self.run_test_once_with_action("right_click"),
        ).pack(side=tk.LEFT)

    def _build_logs_tab(self) -> None:
        toolbar = ttk.Frame(self.logs_tab, style="Panel.TFrame")
        toolbar.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(
            toolbar,
            text="Runtime logs",
            style="Body.TLabel",
        ).pack(side=tk.LEFT)
        ttk.Button(toolbar, text="Clear logs", style="Secondary.TButton", command=self.clear_logs).pack(side=tk.RIGHT)

        logs_wrap = ttk.Frame(self.logs_tab, style="Panel.TFrame")
        logs_wrap.pack(fill=tk.BOTH, expand=True)
        logs_wrap.rowconfigure(0, weight=1)
        logs_wrap.columnconfigure(0, weight=1)

        self.log_text = tk.Text(
            logs_wrap,
            wrap=tk.WORD,
            state=tk.DISABLED,
            background=self.palette["log_bg"],
            foreground=self.palette["log_fg"],
            insertbackground=self.palette["log_fg"],
            selectbackground=self.palette["accent"],
            relief=tk.FLAT,
            font=("Consolas", 10),
            padx=8,
            pady=6,
        )
        self.log_text.grid(row=0, column=0, sticky=tk.NSEW)
        self.log_text.tag_configure("ui", foreground=self.palette["log_ui"])
        self.log_text.tag_configure("test", foreground=self.palette["log_test"])
        self.log_text.tag_configure("input", foreground=self.palette["log_input"])
        self.log_text.tag_configure("error", foreground=self.palette["log_error"])
        self.log_text.tag_configure("muted", foreground=self.palette["log_muted"])

        scrollbar = ttk.Scrollbar(logs_wrap, orient=tk.VERTICAL, command=self.log_text.yview)
        scrollbar.grid(row=0, column=1, sticky=tk.NS)
        self.log_text.configure(yscrollcommand=scrollbar.set)

    def _add_labeled_entry(
        self,
        parent: ttk.Widget,
        label: str,
        variable: tk.StringVar,
        row: int,
        col: int,
        colspan: int = 1,
    ) -> None:
        wrap = ttk.Frame(parent, style="Panel.TFrame")
        wrap.grid(
            row=row,
            column=col,
            columnspan=colspan,
            sticky=tk.EW,
            padx=(0 if col == 0 else 8, 0),
            pady=(0, 6),
        )
        ttk.Label(wrap, text=label, style="Body.TLabel").pack(anchor=tk.W)
        entry = ttk.Entry(wrap, textvariable=variable)
        entry.pack(fill=tk.X)
        self.input_entries.append(entry)

    def _window_label(self, info: WindowInfo) -> str:
        quality = " (dobre)" if info.class_name.lower().startswith("eter") else ""
        return f"{info.title}{quality}  [{info.width}x{info.height}]  hwnd={info.hwnd}"

    def _is_good_window(self, info: WindowInfo) -> bool:
        return info.class_name.lower().startswith("eter")

    def _pick_preferred_window(
        self,
        matches: list[WindowInfo],
        *,
        query: str = "",
        require_good: bool = False,
    ) -> WindowInfo | None:
        if not matches:
            return None
        candidates = matches
        if require_good:
            good_only = [item for item in matches if self._is_good_window(item)]
            if not good_only:
                return None
            candidates = good_only

        fg = get_foreground_window_info()
        fg_hwnd = int(fg.hwnd) if fg is not None else 0
        q = query.strip().lower()

        def _priority(info: WindowInfo) -> tuple[int, int, int]:
            score = 0
            title_l = info.title.lower()
            if self._is_good_window(info):
                score += 1000
            if q and q in title_l:
                score += 120
            if "metin" in title_l:
                score += 60
            if fg_hwnd and info.hwnd == fg_hwnd:
                score += 40
            area = max(1, int(info.width) * int(info.height))
            return (score, area, -abs(int(info.hwnd)))

        return max(candidates, key=_priority)

    def _set_selected_window(
        self,
        info: WindowInfo,
        *,
        log: bool = True,
        apply_region: bool = True,
    ) -> None:
        self.selected_window = info
        if apply_region:
            self._apply_region_from_window(info)
        self.window_selected_var.set(
            f"Wybrane okno: {info.title} (hwnd={info.hwnd}, x={info.left}, y={info.top}, w={info.width}, h={info.height})"
        )
        if log:
            self.append_log(f"[UI] Wybrano okno: {info.title} (hwnd={info.hwnd}).")

    def _refresh_window_matches(self, log: bool = True, select_first: bool = True) -> None:
        query = self.window_query_var.get().strip()
        matches = list_visible_windows(query)
        self.window_matches = matches
        if self.window_combo is None:
            return
        labels = [self._window_label(item) for item in matches]
        self.window_combo.configure(values=labels)
        if not matches:
            self.window_combo.set("")
            self.selected_window = None
            self.window_selected_var.set("Brak okna pasujacego do wyszukiwania")
            if log:
                self.append_log("[UI] Nie znaleziono okna dla podanego filtra.")
            return
        require_good = not select_first
        preferred = self._pick_preferred_window(
            matches,
            query=query,
            require_good=require_good,
        )
        if preferred is not None:
            preferred_idx = next(
                (idx for idx, item in enumerate(matches) if int(item.hwnd) == int(preferred.hwnd)),
                -1,
            )
            if preferred_idx >= 0:
                self.window_combo.current(preferred_idx)
                self._set_selected_window(matches[preferred_idx], log=False)
                if log:
                    auto_tag = " (dobre)" if self._is_good_window(preferred) else ""
                    self.append_log(
                        f"[UI] Znaleziono {len(matches)} okien. Auto wybrano: {preferred.title}{auto_tag}."
                    )
                return
        if not select_first:
            self.window_combo.set("")
            self.selected_window = None
            self.window_selected_var.set("Wyszukaj i wybierz okno docelowe z listy")
            if log:
                self.append_log(f"[UI] Znaleziono {len(matches)} okien. Wybierz jedno.")
            return
        self.window_combo.current(0)
        self._set_selected_window(matches[0], log=False)
        if log:
            self.append_log(f"[UI] Znaleziono {len(matches)} okien.")

    def _on_window_selected(self, _event: tk.Event | None = None) -> None:
        if self.window_combo is None:
            return
        idx = self.window_combo.current()
        if idx < 0 or idx >= len(self.window_matches):
            return
        self._set_selected_window(self.window_matches[idx])

    def _apply_region_from_window(self, info: WindowInfo) -> None:
        self.left_var.set(str(info.left))
        self.top_var.set(str(info.top))
        self.width_var.set(str(info.width))
        self.height_var.set(str(info.height))
        self._update_region_summary()

    def _use_foreground_window(self) -> None:
        info = get_foreground_window_info()
        if info is None:
            self.append_log("[UI] Nie udalo sie pobrac aktywnego okna.")
            return
        self.window_query_var.set(info.title)
        self._set_selected_window(info)
        if self.window_combo is not None:
            self.window_combo.configure(values=[self._window_label(info)])
            self.window_combo.current(0)

    def _resolve_window_for_start(self) -> WindowInfo | None:
        selected = self.selected_window
        if selected is None:
            self.append_log("[UI] Najpierw wyszukaj i wybierz okno docelowe.")
            return None

        current = get_window_info(selected.hwnd)
        if current is None:
            query = self.window_query_var.get().strip() or selected.title
            refreshed = list_visible_windows(query)
            if not refreshed:
                self.append_log("[UI] Wybrane okno nie jest dostepne.")
                return None
            current = refreshed[0]
            self._set_selected_window(current)

        if self.focus_target_window_var.get():
            focused = focus_window(current.hwnd)
            if not focused:
                self.append_log(f"[UI] Nie udalo sie ustawic fokusu okna: {current.title}")
            time.sleep(0.15)

        # Keep the region selected by the user (e.g. region picker) on start.
        self._set_selected_window(current, log=False, apply_region=False)
        return current

    def open_region_picker(self) -> None:
        if self.region_picker is not None:
            self.append_log("[UI] Region picker jest już otwarty.")
            return
        self.region_picker = RegionPicker(
            self.root,
            on_select=self._apply_region_from_picker,
            on_close=self._clear_region_picker_reference,
        )
        self.append_log("[UI] Region picker uruchomiony.")

    def _apply_region_from_picker(self, left: int, top: int, width: int, height: int) -> None:
        self.left_var.set(str(left))
        self.top_var.set(str(top))
        self.width_var.set(str(width))
        self.height_var.set(str(height))
        self.append_log(f"[UI] Region ustawiony z selektora: ({left},{top},{width},{height}).")
        self._update_region_summary()

    def _parse_region_dict(self, raw_region: Any) -> dict[str, int] | None:
        if not isinstance(raw_region, dict):
            return None
        try:
            left = int(raw_region.get("left", 0))
            top = int(raw_region.get("top", 0))
            width = int(raw_region.get("width", 0))
            height = int(raw_region.get("height", 0))
        except (TypeError, ValueError):
            return None
        if width <= 0 or height <= 0:
            return None
        return {"left": left, "top": top, "width": width, "height": height}

    def _get_minimap_region_from_vars(self) -> dict[str, int] | None:
        try:
            left = int(self.minimap_left_var.get().strip())
            top = int(self.minimap_top_var.get().strip())
            width = int(self.minimap_width_var.get().strip())
            height = int(self.minimap_height_var.get().strip())
        except ValueError:
            return None
        if width <= 0 or height <= 0:
            return None
        return {"left": left, "top": top, "width": width, "height": height}

    def _set_minimap_region_vars(self, left: int, top: int, width: int, height: int) -> None:
        self.minimap_left_var.set(str(left))
        self.minimap_top_var.set(str(top))
        self.minimap_width_var.set(str(width))
        self.minimap_height_var.set(str(height))

    def _get_proximity_region_from_vars(self) -> dict[str, int] | None:
        try:
            left = int(self.proximity_left_var.get().strip())
            top = int(self.proximity_top_var.get().strip())
            width = int(self.proximity_width_var.get().strip())
            height = int(self.proximity_height_var.get().strip())
        except ValueError:
            return None
        if width <= 0 or height <= 0:
            return None
        return {"left": left, "top": top, "width": width, "height": height}

    def _set_proximity_region_vars(self, left: int, top: int, width: int, height: int) -> None:
        self.proximity_left_var.set(str(left))
        self.proximity_top_var.set(str(top))
        self.proximity_width_var.set(str(width))
        self.proximity_height_var.set(str(height))

    def _load_minimap_settings(self) -> None:
        config = self._read_config()
        minimap = config.get("minimap")
        if not isinstance(minimap, dict):
            minimap = {}
        self.minimap_tracking_enabled_var.set(bool(minimap.get("enabled", False)))
        region = self._parse_region_dict(minimap.get("region"))
        if region is None:
            self._set_minimap_region_vars(0, 0, 0, 0)
        else:
            self._set_minimap_region_vars(
                region["left"],
                region["top"],
                region["width"],
                region["height"],
            )
        self._update_minimap_region_summary()

    def _load_player_anchor_settings(self) -> None:
        config = self._read_config()
        anchor = config.get("player_anchor")
        if not isinstance(anchor, dict):
            anchor = {}
        self.player_anchor_enabled_var.set(bool(anchor.get("enabled", False)))
        self.player_anchor_file_var.set(str(anchor.get("file", "")).strip())
        try:
            threshold = max(0.0, min(1.0, float(anchor.get("threshold", 0.80))))
        except (TypeError, ValueError):
            threshold = 0.80
        self.player_anchor_threshold_var.set(f"{threshold:.2f}")
        try:
            interval_s = max(0.0, float(anchor.get("scan_delay_s", anchor.get("click_interval_s", 6.0))))
        except (TypeError, ValueError):
            interval_s = 6.0
        self.player_anchor_interval_var.set(f"{interval_s:.2f}")

    def _load_proximity_combat_settings(self) -> None:
        config = self._read_config()
        proximity = config.get("proximity_combat")
        if not isinstance(proximity, dict):
            proximity = {}
        self.proximity_combat_enabled_var.set(bool(proximity.get("enabled", False)))
        self.proximity_orbit_enabled_var.set(bool(proximity.get("orbit_enabled", True)))
        region = self._parse_region_dict(proximity.get("region"))
        if region is None:
            self._set_proximity_region_vars(0, 0, 0, 0)
        else:
            self._set_proximity_region_vars(
                region["left"],
                region["top"],
                region["width"],
                region["height"],
            )
        self._update_proximity_region_summary()

    def _save_minimap_settings(self) -> None:
        config = self._read_config()
        minimap = config.get("minimap")
        if not isinstance(minimap, dict):
            minimap = {}
        minimap["enabled"] = bool(self.minimap_tracking_enabled_var.get())
        region = self._get_minimap_region_from_vars()
        minimap["region"] = (
            region
            if region is not None
            else {"left": 0, "top": 0, "width": 0, "height": 0}
        )
        config["minimap"] = minimap
        self._write_config(config)
        self._update_minimap_region_summary()
        enabled_text = "on" if minimap["enabled"] else "off"
        self.append_log(f"[UI] Minimap tracker: {enabled_text}.")

    def _save_player_anchor_settings(self) -> None:
        threshold_raw = self.player_anchor_threshold_var.get().strip()
        try:
            threshold = max(0.0, min(1.0, float(threshold_raw)))
        except ValueError:
            self.append_log(f"[UI] Invalid float for player anchor threshold: '{threshold_raw}'")
            return
        interval_s = self.get_float(self.player_anchor_interval_var, "player anchor scan delay", minimum=0.0)
        if interval_s is None:
            return
        config = self._read_config()
        anchor = config.get("player_anchor")
        if not isinstance(anchor, dict):
            anchor = {}
        anchor["enabled"] = bool(self.player_anchor_enabled_var.get())
        anchor["file"] = self.player_anchor_file_var.get().strip()
        anchor["threshold"] = float(threshold)
        anchor["scan_delay_s"] = float(interval_s)
        anchor["click_interval_s"] = float(interval_s)
        config["player_anchor"] = anchor
        self._write_config(config)
        state = "on" if anchor["enabled"] else "off"
        self.append_log(
            "[UI] Player anchor: "
            f"{state}, threshold={float(threshold):.2f}, scan_delay={float(interval_s):.2f}s."
        )

    def _save_proximity_combat_settings(self) -> None:
        config = self._read_config()
        proximity = config.get("proximity_combat")
        if not isinstance(proximity, dict):
            proximity = {}
        proximity["enabled"] = bool(self.proximity_combat_enabled_var.get())
        proximity["orbit_enabled"] = bool(self.proximity_orbit_enabled_var.get())
        region = self._get_proximity_region_from_vars()
        proximity["region"] = (
            region
            if region is not None
            else {"left": 0, "top": 0, "width": 0, "height": 0}
        )
        config["proximity_combat"] = proximity
        self._write_config(config)
        self._update_proximity_region_summary()
        enabled_text = "on" if proximity["enabled"] else "off"
        orbit_text = "on" if proximity["orbit_enabled"] else "off"
        self.append_log(f"[UI] Proximity combat: {enabled_text}, orbit: {orbit_text}.")

    def open_minimap_region_picker(self) -> None:
        if self.region_picker is not None:
            self.append_log("[UI] Region picker jest już otwarty.")
            return
        self.region_picker = RegionPicker(
            self.root,
            on_select=self._apply_minimap_region_from_picker,
            on_close=self._clear_region_picker_reference,
            label_text="Zaznacz strefę minimapy. Włączona lupa x8 dla precyzji. ESC Anuluj.",
            enable_magnifier=True,
            magnifier_zoom=8,
            magnifier_size=300,
        )
        self.append_log("[UI] Picker minimapy uruchomiony.")

    def _apply_minimap_region_from_picker(self, left: int, top: int, width: int, height: int) -> None:
        self._set_minimap_region_vars(left, top, width, height)
        self._update_minimap_region_summary()
        self._save_minimap_settings()
        self.append_log(f"[UI] Region minimapy: ({left},{top},{width},{height}).")

    def _pick_player_anchor_file(self) -> None:
        file_path = filedialog.askopenfilename(
            title="Wybierz screen nicku gracza",
            filetypes=[("Image files", "*.png *.jpg *.jpeg *.bmp *.gif")],
        )
        if not file_path:
            return
        src = Path(file_path)
        if not src.exists():
            self.append_log(f"[UI] Plik nie istnieje: {file_path}")
            return
        dest_dir = self.templates_dir
        dest = dest_dir / src.name
        try:
            shutil.copy2(src, dest)
        except Exception as exc:
            self.append_log(f"[UI] Błąd kopiowania pliku nicku: {exc}")
            return
        rel_path = os.path.relpath(dest, self.project_dir)
        self.player_anchor_file_var.set(rel_path)
        self._save_player_anchor_settings()
        self.append_log(f"[UI] Player anchor template: {rel_path}")

    def open_proximity_region_picker(self) -> None:
        if self.region_picker is not None:
            self.append_log("[UI] Region picker jest już otwarty.")
            return
        self.region_picker = RegionPicker(
            self.root,
            on_select=self._apply_proximity_region_from_picker,
            on_close=self._clear_region_picker_reference,
            label_text="Zaznacz obszar blisko postaci. W tym polu wykryte moby uruchomią trzymanie spacji. ESC Anuluj.",
            enable_magnifier=True,
            magnifier_zoom=6,
            magnifier_size=280,
        )
        self.append_log("[UI] Picker obszaru bliskiego combatu uruchomiony.")

    def _apply_proximity_region_from_picker(self, left: int, top: int, width: int, height: int) -> None:
        self._set_proximity_region_vars(left, top, width, height)
        self._update_proximity_region_summary()
        self._save_proximity_combat_settings()
        self.append_log(f"[UI] Region bliskiego combatu: ({left},{top},{width},{height}).")

    def _clear_region_picker_reference(self) -> None:
        self.region_picker = None

    def _update_region_summary(self) -> None:
        summary = (
            f"left={self.left_var.get()} "
            f"top={self.top_var.get()} "
            f"width={self.width_var.get()} "
            f"height={self.height_var.get()}"
        )
        self.region_summary_var.set(f"Region: {summary}")

    def _update_minimap_region_summary(self) -> None:
        region = self._get_minimap_region_from_vars()
        if region is None:
            self.minimap_region_summary_var.set(
                "Minimapa: region nieustawiony. Użyj selektora obok."
            )
            return
        enabled = "on" if self.minimap_tracking_enabled_var.get() else "off"
        summary = (
            f"left={region['left']} top={region['top']} "
            f"width={region['width']} height={region['height']}"
        )
        self.minimap_region_summary_var.set(f"Minimapa ({enabled}): {summary}")

    def _update_proximity_region_summary(self) -> None:
        region = self._get_proximity_region_from_vars()
        if region is None:
            self.proximity_region_summary_var.set(
                "Bliski combat: region nieustawiony. Użyj selektora obok."
            )
            return
        enabled = "on" if self.proximity_combat_enabled_var.get() else "off"
        summary = (
            f"left={region['left']} top={region['top']} "
            f"width={region['width']} height={region['height']}"
        )
        self.proximity_region_summary_var.set(f"Bliski combat ({enabled}): {summary}")

    def _get_hp_region_from_vars(self) -> dict[str, int] | None:
        try:
            left = int(self.hp_left_var.get().strip())
            top = int(self.hp_top_var.get().strip())
            width = int(self.hp_width_var.get().strip())
            height = int(self.hp_height_var.get().strip())
        except ValueError:
            return None
        if width <= 0 or height <= 0:
            return None
        return {"left": left, "top": top, "width": width, "height": height}

    def _set_hp_region_vars(self, left: int, top: int, width: int, height: int) -> None:
        self.hp_left_var.set(str(left))
        self.hp_top_var.set(str(top))
        self.hp_width_var.set(str(width))
        self.hp_height_var.set(str(height))

    def _update_hp_region_summary(self) -> None:
        region = self._get_hp_region_from_vars()
        if region is None:
            self.hp_region_summary_var.set("HP bar: region nieustawiony. Użyj selektora obok.")
            return
        enabled = "on" if self.health_potion_enabled_var.get() else "off"
        summary = (
            f"left={region['left']} top={region['top']} "
            f"width={region['width']} height={region['height']}"
        )
        self.hp_region_summary_var.set(f"HP bar ({enabled}): {summary}")

    def _load_hp_potion_settings(self) -> None:
        config = self._read_config()
        hp = config.get("health_potion")
        if not isinstance(hp, dict):
            hp = {}
        self.health_potion_enabled_var.set(bool(hp.get("enabled", False)))
        try:
            self.hp_threshold_var.set(str(float(hp.get("hp_threshold_pct", 70.0))))
        except (TypeError, ValueError):
            self.hp_threshold_var.set("70.0")
        region = self._parse_region_dict(hp.get("region"))
        if region is None:
            self._set_hp_region_vars(0, 0, 0, 0)
        else:
            self._set_hp_region_vars(region["left"], region["top"], region["width"], region["height"])
        self._update_hp_region_summary()

    def _save_hp_potion_settings(self) -> None:
        config = self._read_config()
        hp = config.get("health_potion")
        if not isinstance(hp, dict):
            hp = {}
        hp["enabled"] = bool(self.health_potion_enabled_var.get())
        try:
            hp["hp_threshold_pct"] = float(self.hp_threshold_var.get().strip())
        except ValueError:
            hp["hp_threshold_pct"] = 70.0
        region = self._get_hp_region_from_vars()
        hp["region"] = region if region is not None else {"left": 0, "top": 0, "width": 0, "height": 0}
        config["health_potion"] = hp
        self._write_config(config)
        self._update_hp_region_summary()
        enabled_text = "on" if hp["enabled"] else "off"
        self.append_log(f"[UI] Auto HP mikstury: {enabled_text}.")

    def open_hp_region_picker(self) -> None:
        if self.region_picker is not None:
            self.append_log("[UI] Region picker jest już otwarty.")
            return
        self.region_picker = RegionPicker(
            self.root,
            on_select=self._apply_hp_region_from_picker,
            on_close=self._clear_region_picker_reference,
            label_text="Zaznacz cały pasek HP. Bot mierzy ilość czerwieni. Włączona lupa. ESC Anuluj.",
            enable_magnifier=True,
            magnifier_zoom=6,
            magnifier_size=280,
        )
        self.append_log("[UI] Picker paska HP uruchomiony.")

    def _apply_hp_region_from_picker(self, left: int, top: int, width: int, height: int) -> None:
        self._set_hp_region_vars(left, top, width, height)
        self._update_hp_region_summary()
        self._save_hp_potion_settings()
        self.append_log(f"[UI] Region paska HP: ({left},{top},{width},{height}).")

    def _load_auto_keys_settings(self) -> None:
        config = self._read_config()
        auto_keys = config.get("auto_keys")
        if not isinstance(auto_keys, dict):
            auto_keys = {}
        self.auto_keys_enabled_var.set(bool(auto_keys.get("enabled", False)))
        try:
            press_count = max(1, int(auto_keys.get("press_count", 2)))
        except (TypeError, ValueError):
            press_count = 2
        self.auto_key_press_count_var.set(str(press_count))
        try:
            press_hold_s = max(0.0, float(auto_keys.get("press_hold_s", 0.05)))
        except (TypeError, ValueError):
            press_hold_s = 0.05
        self.auto_key_press_hold_var.set(f"{press_hold_s:.2f}")
        try:
            press_gap_s = max(0.0, float(auto_keys.get("press_gap_s", 0.04)))
        except (TypeError, ValueError):
            press_gap_s = 0.04
        self.auto_key_press_gap_var.set(f"{press_gap_s:.2f}")
        self.auto_key_use_key_down_up_var.set(bool(auto_keys.get("use_key_down_up", True)))
        for key_name in AUTO_SKILL_KEYS:
            self.auto_key_interval_vars[key_name].set("")
        raw_schedule = auto_keys.get("schedule")
        if isinstance(raw_schedule, list):
            for entry in raw_schedule:
                if not isinstance(entry, dict):
                    continue
                key_name = str(entry.get("key", "")).strip().lower()
                if key_name not in self.auto_key_interval_vars:
                    continue
                try:
                    interval_s = float(entry.get("interval_s", 0.0))
                except (TypeError, ValueError):
                    continue
                if interval_s <= 0:
                    continue
                self.auto_key_interval_vars[key_name].set(f"{interval_s:.2f}")

    def _save_auto_keys_settings(self) -> bool:
        press_count = self.get_int(self.auto_key_press_count_var, "auto key press count")
        if press_count is None:
            return False
        if press_count <= 0:
            self.append_log("[UI] auto key press count musi byc > 0.")
            return False
        press_hold_s = self.get_float(self.auto_key_press_hold_var, "auto key press hold", minimum=0.0)
        if press_hold_s is None:
            return False
        press_gap_s = self.get_float(self.auto_key_press_gap_var, "auto key press gap", minimum=0.0)
        if press_gap_s is None:
            return False
        schedule: list[dict[str, Any]] = []
        for key_name in AUTO_SKILL_KEYS:
            raw_value = self.auto_key_interval_vars[key_name].get().strip()
            if not raw_value:
                continue
            try:
                interval_s = float(raw_value)
            except ValueError:
                self.append_log(f"[UI] Invalid float for auto key {key_name}: '{raw_value}'")
                return False
            if interval_s <= 0:
                self.append_log(f"[UI] auto key {key_name}: interval musi byc > 0.")
                return False
            schedule.append({"key": key_name, "interval_s": float(interval_s)})
        config = self._read_config()
        auto_keys = config.get("auto_keys")
        if not isinstance(auto_keys, dict):
            auto_keys = {}
        auto_keys["enabled"] = bool(self.auto_keys_enabled_var.get())
        auto_keys["press_count"] = int(press_count)
        auto_keys["press_hold_s"] = float(press_hold_s)
        auto_keys["press_gap_s"] = float(press_gap_s)
        auto_keys["use_key_down_up"] = bool(self.auto_key_use_key_down_up_var.get())
        auto_keys["schedule"] = schedule
        config["auto_keys"] = auto_keys
        self._write_config(config)
        enabled_text = "on" if auto_keys["enabled"] else "off"
        summary = ", ".join(f"{item['key']}={item['interval_s']:.2f}s" for item in schedule) if schedule else "brak"
        cast_mode = "hold" if auto_keys["use_key_down_up"] else "press"
        self.append_log(
            f"[UI] Auto klawisze: {enabled_text} ({summary}), "
            f"cast={cast_mode} x{int(press_count)} hold={float(press_hold_s):.2f}s gap={float(press_gap_s):.2f}s."
        )
        return True

    def set_status(self, text: str, kind: str) -> None:
        self.status_var.set(text)
        style_name = "StatusIdle.TLabel"
        if kind == "running":
            style_name = "StatusRun.TLabel"
        elif kind == "warn":
            style_name = "StatusWarn.TLabel"
        self.status_badge.configure(style=style_name)

    def append_log(self, line: str) -> None:
        self.log_text.configure(state=tk.NORMAL)
        lower = line.lower()
        if "[ui]" in lower:
            tag = "ui"
        elif "[test]" in lower:
            tag = "test"
        elif "[input]" in lower:
            tag = "input"
        elif any(w in lower for w in ("error", "failed", "exception", "traceback")):
            tag = "error"
        elif any(w in lower for w in ("warning", "warn")):
            tag = "muted"
        else:
            tag = None
        self.log_text.insert(tk.END, line + "\n", tag)
        self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)

    def clear_logs(self) -> None:
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.delete("1.0", tk.END)
        self.log_text.configure(state=tk.DISABLED)

    def set_running_state(self, running: bool) -> None:
        state = tk.DISABLED if running else tk.NORMAL
        for entry in self.input_entries:
            entry.configure(state=state)
        for widget in self.window_controls:
            widget.configure(state=state)
        self.preview_check.configure(state=state)
        if self.simple_preview_check is not None:
            self.simple_preview_check.configure(state=state)
        self.start_btn.configure(state=tk.DISABLED if running else tk.NORMAL)
        self.stop_btn.configure(state=tk.NORMAL if running else tk.DISABLED)
        if self.simple_start_btn is not None:
            self.simple_start_btn.configure(state=tk.DISABLED if running else tk.NORMAL)
        if self.simple_stop_btn is not None:
            self.simple_stop_btn.configure(state=tk.NORMAL if running else tk.DISABLED)

    def get_int(self, var: tk.StringVar, field: str) -> int | None:
        value = var.get().strip()
        try:
            return int(value)
        except ValueError:
            self.append_log(f"[UI] Invalid integer for {field}: '{value}'")
            return None

    def get_float(self, var: tk.StringVar, field: str, minimum: float = 0.0) -> float | None:
        value = var.get().strip()
        try:
            parsed = float(value)
        except ValueError:
            self.append_log(f"[UI] Invalid float for {field}: '{value}'")
            return None
        if parsed < minimum:
            self.append_log(f"[UI] {field} must be >= {minimum}.")
            return None
        return parsed

    def set_test_running_state(self, running: bool) -> None:
        self.test_running = running
        self.test_action_combo.configure(state="disabled" if running else "readonly")
        self.test_delay_entry.configure(state=tk.DISABLED if running else tk.NORMAL)
        self.test_interval_entry.configure(state=tk.DISABLED if running else tk.NORMAL)
        self.test_once_btn.configure(state=tk.DISABLED if running else tk.NORMAL)
        self.test_start_btn.configure(state=tk.DISABLED if running else tk.NORMAL)
        self.test_stop_btn.configure(state=tk.NORMAL if running else tk.DISABLED)

    def perform_test_action(self, action: str) -> bool:
        if self.test_controller is None:
            try:
                config = self._read_config()
                prefer_autoit_click = bool(config.get("prefer_autoit_click", False))
                prefer_pywinauto_click = bool(config.get("prefer_pywinauto_click", False))
                click_backend = str(config.get("click_backend", "")).strip().lower()
                vmulti_dll_path = str(
                    config.get("vmulti_dll_path", ".temp\\vmulti-mice\\DLL\\mice.dll")
                ).strip()
                arduino_port = str(config.get("arduino_port", "COM6")).strip()
                try:
                    arduino_baudrate = int(config.get("arduino_baudrate", 115200))
                except (TypeError, ValueError):
                    arduino_baudrate = 115200
                try:
                    arduino_timeout_s = float(config.get("arduino_timeout_s", 1.0))
                except (TypeError, ValueError):
                    arduino_timeout_s = 1.0
                try:
                    arduino_connect_delay_s = float(config.get("arduino_connect_delay_s", 2.0))
                except (TypeError, ValueError):
                    arduino_connect_delay_s = 2.0
                self.test_controller = create_input_controller(
                    prefer_direct=True,
                    failsafe=True,
                    prefer_autoit_click=prefer_autoit_click,
                    prefer_pywinauto_click=prefer_pywinauto_click,
                    click_backend=click_backend,
                    vmulti_dll_path=vmulti_dll_path,
                    arduino_port=arduino_port,
                    arduino_baudrate=arduino_baudrate,
                    arduino_timeout_s=arduino_timeout_s,
                    arduino_connect_delay_s=arduino_connect_delay_s,
                )
                backend_line = f"[TEST] input_backend={self.test_controller.backend_name}"
                if self.test_controller.click_backend_name != self.test_controller.backend_name:
                    backend_line += f" click_backend={self.test_controller.click_backend_name}"
                if self.test_controller.click_backend_name == "arduino":
                    backend_line += f" arduino_port={arduino_port} baud={arduino_baudrate}"
                if click_backend and self.test_controller.click_backend_name != click_backend:
                    backend_line += f" requested_click_backend={click_backend}"
                self.log_queue.put(backend_line)
            except RuntimeError as exc:
                self.log_queue.put(f"[TEST] {exc}")
                return False

        try:
            if action == "space":
                self.test_controller.press("space")
            elif action == "left_click":
                self.test_controller.click(button="left")
            elif action == "right_click":
                self.test_controller.click(button="right")
            else:
                self.log_queue.put(f"[TEST] Unknown action: {action}")
                return False
        except Exception as exc:
            self.log_queue.put(f"[TEST] Input action failed: {exc}")
            return False
        return True

    def run_test_once(self) -> None:
        delay_s = self.get_float(self.test_delay_var, "start delay", minimum=0.0)
        if delay_s is None:
            return
        action = self.test_action_var.get().strip()
        thread = threading.Thread(
            target=self._run_test_once_worker,
            args=(action, delay_s),
            daemon=True,
        )
        thread.start()

    def run_test_once_with_action(self, action: str) -> None:
        thread = threading.Thread(
            target=self._run_test_once_worker,
            args=(action, 0.0),
            daemon=True,
        )
        thread.start()

    def _run_test_once_worker(self, action: str, delay_s: float) -> None:
        self.log_queue.put(f"[TEST] One-shot '{action}' in {delay_s:.2f}s")
        if delay_s > 0:
            time.sleep(delay_s)
        if self.perform_test_action(action):
            self.log_queue.put(f"[TEST] Executed: {action}")

    def start_test_auto(self) -> None:
        if self.test_running:
            self.append_log("[TEST] Auto test already running.")
            return
        delay_s = self.get_float(self.test_delay_var, "start delay", minimum=0.0)
        interval_s = self.get_float(self.test_interval_var, "auto interval", minimum=0.05)
        if delay_s is None or interval_s is None:
            return
        action = self.test_action_var.get().strip()
        self.test_stop_event.clear()
        self.set_test_running_state(True)
        self.log_queue.put(
            f"[TEST] Auto start: action={action} delay={delay_s:.2f}s interval={interval_s:.2f}s"
        )
        self.test_thread = threading.Thread(
            target=self._run_test_auto_worker,
            args=(action, delay_s, interval_s),
            daemon=True,
        )
        self.test_thread.start()

    def _run_test_auto_worker(self, action: str, delay_s: float, interval_s: float) -> None:
        if delay_s > 0 and self.test_stop_event.wait(delay_s):
            self.log_queue.put("__TEST_EXIT__")
            return
        while not self.test_stop_event.is_set():
            if self.perform_test_action(action):
                self.log_queue.put(f"[TEST] Executed: {action}")
            if self.test_stop_event.wait(interval_s):
                break
        self.log_queue.put("__TEST_EXIT__")

    def stop_test_auto(self) -> None:
        if not self.test_running:
            self.append_log("[TEST] Auto test is not running.")
            return
        self.log_queue.put("[TEST] Stopping auto test...")
        self.test_stop_event.set()

    def start_simple_bot(self) -> None:
        if self.process and self.process.poll() is None:
            self.append_log("[UI] Bot is already running.")
            return
        if not self._save_simple_bot_settings(log=False):
            self.append_log("[UI] Nie można uruchomić Simple Bot: popraw ustawienia.")
            return

        window_info = self._resolve_window_for_start()
        if window_info is None:
            return
        self.append_log(
            "[UI] Simple start dla okna: "
            f"{window_info.title} ({window_info.left},{window_info.top},{window_info.width},{window_info.height})"
        )

        left = self.get_int(self.left_var, "left")
        top = self.get_int(self.top_var, "top")
        width = self.get_int(self.width_var, "width")
        height = self.get_int(self.height_var, "height")
        if None in (left, top, width, height):
            return
        if width <= 0 or height <= 0:
            self.append_log("[UI] Width and height must be > 0.")
            return

        config_path = "bot_config.json"
        if self.is_frozen:
            if not self.simple_bot_exe_path.exists():
                self.append_log(
                    "[UI] W buildzie nie znaleziono bot_simple.exe. "
                    "Simple Bot uruchom z wersji pythonowej launchera."
                )
                return
            cmd = [
                str(self.simple_bot_exe_path),
                "--config",
                config_path,
                "--left",
                str(left),
                "--top",
                str(top),
                "--width",
                str(width),
                "--height",
                str(height),
            ]
        else:
            cmd = [
                sys.executable,
                "-u",
                "bot_simple.py",
                "--config",
                config_path,
                "--left",
                str(left),
                "--top",
                str(top),
                "--width",
                str(width),
                "--height",
                str(height),
            ]
        if self.simple_preview_var.get():
            cmd.append("--preview")

        try:
            self.process = subprocess.Popen(
                cmd,
                cwd=self.project_dir,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
        except Exception as exc:
            self.append_log(f"[UI] Failed to start simple bot: {exc}")
            self.process = None
            return

        self.append_log(f"[UI] Started simple: {' '.join(cmd)}")
        self.set_status("Running (Simple)", "running")
        self.set_running_state(True)
        thread = threading.Thread(target=self._read_process_output, daemon=True)
        thread.start()

    def start_bot(self) -> None:
        if self.process and self.process.poll() is None:
            self.append_log("[UI] Bot is already running.")
            return
        if not self._save_auto_keys_settings():
            self.append_log("[UI] Nie można uruchomić: popraw ustawienia Auto klawiszy.")
            return

        window_info = self._resolve_window_for_start()
        if window_info is None:
            return
        self.append_log(
            "[UI] Start dla okna: "
            f"{window_info.title} ({window_info.left},{window_info.top},{window_info.width},{window_info.height})"
        )

        left = self.get_int(self.left_var, "left")
        top = self.get_int(self.top_var, "top")
        width = self.get_int(self.width_var, "width")
        height = self.get_int(self.height_var, "height")
        if None in (left, top, width, height):
            return
        if width <= 0 or height <= 0:
            self.append_log("[UI] Width and height must be > 0.")
            return

        config_path = "bot_config.json"
        if self.is_frozen:
            bot_exe_to_use = self.bot_exe_fallback_path if self.bot_exe_fallback_path.exists() else self.bot_exe_path
            if not bot_exe_to_use.exists():
                self.append_log(
                    f"[UI] Nie znaleziono bot.exe/bot_fixed.exe obok launchera: {self.project_dir}"
                )
                return
            cmd = [
                str(bot_exe_to_use),
                "--config",
                config_path,
                "--left",
                str(left),
                "--top",
                str(top),
                "--width",
                str(width),
                "--height",
                str(height),
            ]
        else:
            cmd = [
                sys.executable,
                "-u",
                "bot.py",
                "--config",
                config_path,
                "--left",
                str(left),
                "--top",
                str(top),
                "--width",
                str(width),
                "--height",
                str(height),
            ]
        if self.preview_var.get():
            cmd.append("--preview")

        try:
            self.process = subprocess.Popen(
                cmd,
                cwd=self.project_dir,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
        except Exception as exc:
            self.append_log(f"[UI] Failed to start bot: {exc}")
            self.process = None
            return

        self.append_log(f"[UI] Started: {' '.join(cmd)}")
        self.set_status("Running", "running")
        self.set_running_state(True)

        thread = threading.Thread(target=self._read_process_output, daemon=True)
        thread.start()

    def _read_process_output(self) -> None:
        proc = self.process
        if proc is None or proc.stdout is None:
            return
        try:
            for raw_line in proc.stdout:
                self.log_queue.put(raw_line.rstrip("\n"))
        finally:
            code = proc.wait()
            self.log_queue.put(f"[UI] Bot process exited with code {code}.")
            self.log_queue.put("__PROCESS_EXIT__")

    def stop_bot(self) -> None:
        proc = self.process
        if proc is None or proc.poll() is not None:
            self.append_log("[UI] Bot is not running.")
            self.set_running_state(False)
            self.set_status("Idle", "idle")
            return

        self.append_log("[UI] Stopping bot...")
        self.set_status("Stopping...", "warn")
        proc.terminate()

    def toggle_preview_only(self) -> None:
        if self.preview_process and self.preview_process.poll() is None:
            self.stop_preview_only()
        else:
            self.start_preview_only()

    def start_preview_only(self) -> None:
        if self.preview_process and self.preview_process.poll() is None:
            self.append_log("[UI] Preview is already running.")
            return

        window_info = self._resolve_window_for_start()
        if window_info is None:
            return

        left = self.get_int(self.left_var, "left")
        top = self.get_int(self.top_var, "top")
        width = self.get_int(self.width_var, "width")
        height = self.get_int(self.height_var, "height")
        if None in (left, top, width, height):
            return
        if width <= 0 or height <= 0:
            self.append_log("[UI] Width and height must be > 0.")
            return

        config_path = "bot_config.json"
        if self.is_frozen:
            bot_exe_to_use = self.bot_exe_fallback_path if self.bot_exe_fallback_path.exists() else self.bot_exe_path
            if not bot_exe_to_use.exists():
                self.append_log(f"[UI] Nie znaleziono bot.exe obok launchera: {self.project_dir}")
                return
            cmd = [str(bot_exe_to_use), "--config", config_path,
                   "--left", str(left), "--top", str(top),
                   "--width", str(width), "--height", str(height), "--preview-only"]
        else:
            cmd = [sys.executable, "-u", "bot.py", "--config", config_path,
                   "--left", str(left), "--top", str(top),
                   "--width", str(width), "--height", str(height), "--preview-only"]

        try:
            self.preview_process = subprocess.Popen(
                cmd,
                cwd=self.project_dir,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
        except Exception as exc:
            self.append_log(f"[UI] Failed to start preview: {exc}")
            self.preview_process = None
            return

        self.append_log("[UI] Preview started (bez akcji).")
        self.preview_btn.configure(text="Stop preview", style="Danger.TButton")
        t = threading.Thread(target=self._read_preview_output, daemon=True)
        t.start()

    def stop_preview_only(self) -> None:
        proc = self.preview_process
        if proc is None or proc.poll() is not None:
            self.preview_process = None
            self.preview_btn.configure(text="Preview", style="Secondary.TButton")
            return
        proc.terminate()
        self.preview_process = None
        self.preview_btn.configure(text="Preview", style="Secondary.TButton")
        self.append_log("[UI] Preview stopped.")

    def _read_preview_output(self) -> None:
        proc = self.preview_process
        if proc is None or proc.stdout is None:
            return
        try:
            for raw_line in proc.stdout:
                self.log_queue.put(raw_line.rstrip("\n"))
        finally:
            proc.wait()
            self.log_queue.put("__PREVIEW_EXIT__")

    def flush_logs(self) -> None:
        while True:
            try:
                line = self.log_queue.get_nowait()
            except queue.Empty:
                break

            if line == "__PROCESS_EXIT__":
                self.process = None
                self.set_running_state(False)
                self.set_status("Idle", "idle")
            elif line == "__TEST_EXIT__":
                self.set_test_running_state(False)
                self.append_log("[TEST] Auto test stopped.")
            elif line == "__PREVIEW_EXIT__":
                self.preview_process = None
                self.preview_btn.configure(text="Preview", style="Secondary.TButton")
                self.append_log("[UI] Preview zakończony.")
            elif line == "__HOTKEY_TOGGLE__":
                self._toggle_bot()
            else:
                self.append_log(line)

        if not self.is_closing:
            self.root.after(100, self.flush_logs)

    def on_close(self) -> None:
        self.is_closing = True
        self._stop_hotkey_listener()
        self.test_stop_event.set()
        for proc in (self.process, self.preview_process):
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    app = BotLauncherUI(root)
    app.append_log("[UI] Ready.")
    root.mainloop()


if __name__ == "__main__":
    main()
