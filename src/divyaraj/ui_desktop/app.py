"""Divyaraj Command Center desktop interface for Divyaraj Assistant."""

from __future__ import annotations

import ctypes
import math
import queue
import shutil
import tkinter as tk
import webbrowser
from datetime import datetime
from queue import SimpleQueue
from threading import Event, Thread
from tkinter import messagebox

import customtkinter as ctk

from divyaraj.config import Settings, load_settings
from divyaraj.core.agent import Agent
from divyaraj.core.llm import OllamaClient
from divyaraj.first_run import (
    OLLAMA_DOWNLOAD_URL,
    SetupCancelled,
    SetupError,
    prepare_first_run,
)
from divyaraj.stt import SpeechToText
from divyaraj.tts import TextToSpeech
from divyaraj.ui_desktop.controller import (
    ConfirmationBroker,
    ConfirmationRequest,
    DesktopController,
    DesktopEvent,
    DesktopJob,
)
from divyaraj.ui_desktop.hotkey import GlobalHotkey, normalize_hotkey
from divyaraj.ui_desktop.settings import save_desktop_settings
from divyaraj.ui_desktop.single_instance import SingleInstanceGuard
from divyaraj.ui_desktop.startup import set_start_with_windows
from divyaraj.ui_desktop.tray import TrayController

# Modern obsidian + sky/emerald/amber/rose palette
BG = "#090d16"
SURFACE = "#0f172a"
SURFACE_ALT = "#162033"
BORDER = "#1e293b"
BORDER_BRIGHT = "#334155"
ACCENT = "#38bdf8"
ACCENT_HOVER = "#7dd3fc"
ACCENT_SOFT = "#0c2d48"
EMERALD = "#34d399"
EMERALD_SOFT = "#052e23"
AMBER = "#fbbf24"
AMBER_SOFT = "#332506"
ROSE = "#fb7185"
ROSE_SOFT = "#3b0f1b"
TEXT_PRIMARY = "#f1f5f9"
TEXT_BODY = "#cbd5e1"
TEXT_MUTED = "#94a3b8"
TEXT_SUBTLE = "#64748b"

PLACEHOLDER = "Message Divyaraj...  (Enter to send, Shift+Enter for newline)"


class SystemMetrics:
    """Zero-dependency Windows system metrics reader using ctypes and shutil."""

    _last_idle: int = 0
    _last_total: int = 0

    @staticmethod
    def get_memory_percent() -> int | None:
        """Return RAM usage percent, or None if unavailable."""
        if not hasattr(ctypes, "windll"):
            return None
        try:

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            mem = MEMORYSTATUSEX()
            mem.dwLength = ctypes.sizeof(mem)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
                return None
            return int(mem.dwMemoryLoad)
        except Exception:
            return None

    @staticmethod
    def get_disk_percent() -> int | None:
        """Return primary disk usage percent, or None if unavailable."""
        try:
            disk = shutil.disk_usage("C:\\" if hasattr(ctypes, "windll") else "/")
            return int((disk.used / max(disk.total, 1)) * 100)
        except OSError:
            return None

    @classmethod
    def get_cpu_percent(cls) -> int | None:
        """Sample approximate CPU utilization via GetSystemTimes on Windows."""
        if not hasattr(ctypes, "windll"):
            return None
        try:

            class FILETIME(ctypes.Structure):
                _fields_ = [
                    ("dwLowDateTime", ctypes.c_ulong),
                    ("dwHighDateTime", ctypes.c_ulong),
                ]

            idle, kernel, user = FILETIME(), FILETIME(), FILETIME()
            if not ctypes.windll.kernel32.GetSystemTimes(
                ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
            ):
                return None
            i = (idle.dwHighDateTime << 32) + idle.dwLowDateTime
            k = (kernel.dwHighDateTime << 32) + kernel.dwLowDateTime
            u = (user.dwHighDateTime << 32) + user.dwLowDateTime
            t = k + u
            prev_idle, prev_total = cls._last_idle, cls._last_total
            cls._last_idle, cls._last_total = i, t
            if prev_total > 0 and t > prev_total:
                idle_delta = i - prev_idle
                total_delta = t - prev_total
                pct = int((1.0 - (idle_delta / max(total_delta, 1))) * 100)
                return max(0, min(100, pct))
            return None
        except Exception:
            return None

    @staticmethod
    def compute_health(
        cpu: int | None, ram: int | None, disk: int | None
    ) -> int | None:
        """Compute an honest 0-100 health score from available metrics."""
        samples = [v for v in (cpu, ram, disk) if v is not None]
        if not samples:
            return None
        return max(0, min(100, round(100 - (sum(samples) / len(samples)))))


def _usage_color(percent: int | None) -> str:
    if percent is None:
        return TEXT_SUBTLE
    if percent >= 85:
        return ROSE
    if percent >= 65:
        return AMBER
    return ACCENT


class DesktopWindow(ctk.CTk):
    """Modern Divyaraj Command Center interface."""

    def __init__(
        self,
        settings: Settings,
        runtime_events: SimpleQueue[str] | None = None,
        instance_guard: SingleInstanceGuard | None = None,
    ) -> None:
        """Initialize window, HUD frames, services, and background workers."""
        super().__init__()
        self.settings = settings
        self.runtime_events = runtime_events or SimpleQueue()
        self.instance_guard = instance_guard
        self.tray: TrayController | None = None
        self.hotkey: GlobalHotkey | None = None
        self.hotkey_active = False
        self.ollama_online: bool | None = None
        self.shutting_down = False
        self.setup_ready = False
        self.setup_events: queue.Queue[tuple[str, str, float | None]] = queue.Queue()
        self.setup_cancel = Event()
        self.setup_thread: Thread | None = None
        self.setup_window: ctk.CTkToplevel | None = None
        self.setup_label: ctk.CTkLabel | None = None
        self.setup_progress: ctk.CTkProgressBar | None = None
        self.setup_retry_button: ctk.CTkButton | None = None
        self.settings_window: ctk.CTkToplevel | None = None

        self._core_angle = 0.0
        self._pulse_phase = 0.0
        self._timer_ids: list[str] = []
        self._chat_wrap = 540
        self._placeholder_active = False
        self._stop_requested = False

        self.title("Divyaraj — Command Center")
        self.geometry("1180x660")
        self.minsize(960, 560)
        self.configure(fg_color=BG)

        self.events: queue.Queue[DesktopEvent] = queue.Queue()
        self.confirmations = ConfirmationBroker(self.events)
        self.llm = OllamaClient(settings)
        self.agent = Agent(
            llm=self.llm,
            confirmation_callback=self.confirmations.confirm,
        )
        self.speech_to_text = SpeechToText(settings)
        self.text_to_speech = TextToSpeech(settings)
        self.controller = DesktopController(
            self.agent,
            self.speech_to_text,
            self.text_to_speech,
            self.events,
        )
        self.voice_enabled = settings.voice_enabled
        self.muted = False
        self.busy = False
        self.recording = False
        self._retry_job: DesktopJob | None = None
        self._active_nav = "command"

        self._build_layout()
        self._start_integrations()
        self._refresh_hubs()
        self._refresh_intel()
        self.protocol("WM_DELETE_WINDOW", self._minimize_to_tray)
        self.bind("<Control-Return>", self._send_shortcut)

        self._schedule(250, self._begin_first_run_setup)
        self._schedule(100, self._poll_events)
        self._schedule(500, self._tick_clock)
        self._schedule(2000, self._tick_system_metrics)
        self._schedule(60, self._animate_core)

    def _schedule(self, delay_ms: int, callback) -> None:
        if self.shutting_down:
            return
        tid = self.after(delay_ms, callback)
        self._timer_ids.append(tid)
        if len(self._timer_ids) > 20:
            self._timer_ids = self._timer_ids[-10:]

    def _start_integrations(self) -> None:
        """Start tray and global hotkey integrations."""
        try:
            self.tray = TrayController(
                on_open=lambda: self.runtime_events.put("open"),
                on_toggle_mute=lambda: self.runtime_events.put("toggle-mute"),
                on_quit=lambda: self.runtime_events.put("quit"),
                is_muted=lambda: self.muted,
                on_error=lambda text: self.runtime_events.put(f"tray-error:{text}"),
            )
            self.tray.start()
        except (ImportError, OSError, RuntimeError):
            self.tray = None
        self._restart_hotkey(show_error=False)

    def _restart_hotkey(self, *, show_error: bool) -> bool:
        """Apply the configured global hotkey and optionally alert on failure."""
        if self.hotkey is not None:
            self.hotkey.stop()
            self.hotkey = None
        try:
            listener = GlobalHotkey(
                self.settings.global_hotkey,
                lambda: self.runtime_events.put("hotkey"),
            )
            listener.start()
        except (ImportError, OSError, RuntimeError, ValueError) as error:
            self.hotkey_active = False
            if show_error:
                messagebox.showwarning(
                    "Global hotkey unavailable",
                    f"Could not register '{self.settings.global_hotkey}': {error}",
                    parent=self,
                )
            return False
        self.hotkey = listener
        self.hotkey_active = True
        return True

    def _build_layout(self) -> None:
        """Build the modernized 3-column Divyaraj Command Center."""
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # ---- Top Header ----
        header = ctk.CTkFrame(
            self,
            fg_color=SURFACE,
            border_color=BORDER,
            border_width=1,
            corner_radius=14,
            height=52,
        )
        header.grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 6))
        header.grid_columnconfigure(1, weight=1)

        brand = ctk.CTkFrame(header, fg_color="transparent")
        brand.grid(row=0, column=0, padx=14, pady=6, sticky="w")
        ctk.CTkLabel(
            brand,
            text="◈ DIVYARAJ",
            font=ctk.CTkFont(family="Segoe UI", size=18, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).pack(side="left")
        ctk.CTkLabel(
            brand,
            text="v2.0",
            font=ctk.CTkFont(family="Consolas", size=10, weight="bold"),
            fg_color=ACCENT_SOFT,
            text_color=ACCENT,
            corner_radius=6,
            padx=7,
            pady=2,
        ).pack(side="left", padx=(8, 0))

        # Segmented navigation pills
        nav_wrap = ctk.CTkFrame(
            header,
            fg_color=BG,
            border_color=BORDER,
            border_width=1,
            corner_radius=10,
        )
        nav_wrap.grid(row=0, column=1, pady=6)
        self._nav_buttons: dict[str, ctk.CTkButton] = {}
        nav_items = [
            ("command", "Command Center", lambda: self._set_nav("command")),
            ("core", "AI Core", self._show_diagnostics),
            ("voice", "Voice", self._toggle_recording),
            ("settings", "Settings", self._open_settings),
        ]
        for key, label, cmd in nav_items:
            btn = ctk.CTkButton(
                nav_wrap,
                text=label,
                height=30,
                width=116 if key == "command" else 84,
                font=ctk.CTkFont(size=11, weight="bold"),
                corner_radius=8,
                command=cmd,
            )
            btn.pack(side="left", padx=3, pady=3)
            self._nav_buttons[key] = btn
        self._set_nav("command")

        # Right status & clock
        right_hdr = ctk.CTkFrame(header, fg_color="transparent")
        right_hdr.grid(row=0, column=2, padx=14, pady=6, sticky="e")

        self.clock_label = ctk.CTkLabel(
            right_hdr,
            text=datetime.now().strftime("%b %d  ·  %I:%M %p"),
            font=ctk.CTkFont(family="Consolas", size=11),
            text_color=TEXT_MUTED,
        )
        self.clock_label.pack(side="left", padx=(0, 10))

        self.sys_status_badge = ctk.CTkLabel(
            right_hdr,
            text="● STARTING",
            font=ctk.CTkFont(family="Consolas", size=10, weight="bold"),
            fg_color=AMBER_SOFT,
            text_color=AMBER,
            corner_radius=8,
            padx=10,
            pady=4,
        )
        self.sys_status_badge.pack(side="left")

        # ---- Main 3-Column Body ----
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.grid(row=1, column=0, sticky="nsew", padx=12, pady=0)
        body.grid_columnconfigure(0, weight=0, minsize=244)
        body.grid_columnconfigure(1, weight=1)
        body.grid_columnconfigure(2, weight=0, minsize=216)
        body.grid_rowconfigure(0, weight=1)

        # ---- Left Sidebar ----
        left_col = ctk.CTkFrame(body, fg_color="transparent")
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 8))

        diag = self._card(left_col)
        diag.pack(fill="x", pady=(0, 6))
        self._card_title(diag, "SYSTEM HEALTH")

        health_pill = ctk.CTkFrame(diag, fg_color=BG, corner_radius=8)
        health_pill.pack(fill="x", padx=12, pady=(0, 6))
        self.health_label = ctk.CTkLabel(
            health_pill,
            text="SAMPLING METRICS...",
            font=ctk.CTkFont(family="Consolas", size=10, weight="bold"),
            text_color=TEXT_MUTED,
        )
        self.health_label.pack(pady=5)

        self.cpu_label, self.cpu_bar = self._metric_row(diag, "CPU")
        self.ram_label, self.ram_bar = self._metric_row(diag, "Memory")
        self.disk_label, self.disk_bar = self._metric_row(diag, "Storage")
        ctk.CTkFrame(diag, fg_color="transparent", height=4).pack()

        hubs = self._card(left_col)
        hubs.pack(fill="x", pady=(0, 6))
        self._card_title(hubs, "CONNECTED HUBS")
        self._hub_labels: dict[str, ctk.CTkLabel] = {}
        for key, label in [
            ("ollama", "Ollama LLM"),
            ("whisper", "Whisper STT"),
            ("tts", "Voice Output"),
            ("memory", "SQLite Memory"),
            ("hotkey", "Global Hotkey"),
            ("tray", "System Tray"),
        ]:
            row = ctk.CTkFrame(hubs, fg_color="transparent")
            row.pack(fill="x", padx=12, pady=1)
            ctk.CTkLabel(
                row,
                text=label,
                font=ctk.CTkFont(size=10),
                text_color=TEXT_BODY,
                height=18,
            ).pack(side="left")
            status_lbl = ctk.CTkLabel(
                row,
                text="...",
                font=ctk.CTkFont(family="Consolas", size=9, weight="bold"),
                text_color=TEXT_SUBTLE,
                height=18,
            )
            status_lbl.pack(side="right")
            self._hub_labels[key] = status_lbl
        ctk.CTkFrame(hubs, fg_color="transparent", height=4).pack()

        intel = self._card(left_col)
        intel.pack(fill="both", expand=True)
        self._card_title(intel, "ACTIVE CONFIG")
        self.intel_label = ctk.CTkLabel(
            intel,
            text="",
            font=ctk.CTkFont(family="Consolas", size=10),
            text_color=TEXT_MUTED,
            justify="left",
            anchor="nw",
        )
        self.intel_label.pack(anchor="w", padx=12, pady=(0, 6))

        # ---- Center Column ----
        center_col = ctk.CTkFrame(body, fg_color="transparent")
        center_col.grid(row=0, column=1, sticky="nsew", padx=4)
        center_col.grid_rowconfigure(1, weight=1)
        center_col.grid_columnconfigure(0, weight=1)

        # Clean horizontal AI Core banner (ring on left, text on right — ZERO overlap!)
        hero = self._card(center_col)
        hero.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        hero.grid_columnconfigure(1, weight=1)

        self.core_canvas = tk.Canvas(
            hero,
            bg=SURFACE,
            highlightthickness=0,
            width=86,
            height=74,
        )
        self.core_canvas.grid(row=0, column=0, padx=(12, 4), pady=4)

        hero_text = ctk.CTkFrame(hero, fg_color="transparent")
        hero_text.grid(row=0, column=1, sticky="w", padx=(4, 10), pady=6)
        self.hero_title = ctk.CTkLabel(
            hero_text,
            text="Divyaraj Core Initializing",
            font=ctk.CTkFont(family="Segoe UI", size=19, weight="bold"),
            text_color=TEXT_PRIMARY,
        )
        self.hero_title.pack(anchor="w")
        self.hero_subtitle = ctk.CTkLabel(
            hero_text,
            text="Checking local Ollama, Whisper, and Piper services...",
            font=ctk.CTkFont(size=12),
            text_color=TEXT_MUTED,
        )
        self.hero_subtitle.pack(anchor="w", pady=(2, 0))

        hero_actions = ctk.CTkFrame(hero, fg_color="transparent")
        hero_actions.grid(row=0, column=2, padx=14, pady=12, sticky="e")
        ctk.CTkButton(
            hero_actions,
            text="Clear Chat",
            width=84,
            height=30,
            font=ctk.CTkFont(size=11),
            fg_color=SURFACE_ALT,
            hover_color=BORDER_BRIGHT,
            text_color=TEXT_BODY,
            corner_radius=8,
            command=self._clear_chat,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            hero_actions,
            text="Diagnostics",
            width=92,
            height=30,
            font=ctk.CTkFont(size=11),
            fg_color=ACCENT_SOFT,
            hover_color="#134269",
            text_color=ACCENT,
            corner_radius=8,
            command=self._show_diagnostics,
        ).pack(side="left")

        # Chat stream
        self.chat = ctk.CTkScrollableFrame(
            center_col,
            fg_color=SURFACE,
            border_color=BORDER,
            border_width=1,
            corner_radius=14,
            scrollbar_button_color=BORDER_BRIGHT,
            scrollbar_button_hover_color=TEXT_SUBTLE,
        )
        self.chat.grid(row=1, column=0, sticky="nsew")
        self.chat.grid_columnconfigure(0, weight=1)
        self.chat.bind("<Configure>", self._on_chat_resize)

        self._render_welcome()

        # ---- Right Sidebar ----
        right_col = ctk.CTkFrame(body, fg_color="transparent")
        right_col.grid(row=0, column=2, sticky="nsew", padx=(8, 0))

        quick_card = self._card(right_col)
        quick_card.pack(fill="x", pady=(0, 10))
        self._card_title(quick_card, "QUICK COMMANDS")

        quick_actions = [
            ("Voice Command", self._toggle_recording),
            (
                "Open File Explorer",
                lambda: self._send_text_as_user("open file explorer"),
            ),
            ("Open Gmail", lambda: self._send_text_as_user("open my gmail")),
            (
                "Web Search",
                lambda: self._send_text_as_user(
                    "search the web for latest tech news"
                ),
            ),
            ("View Notes", lambda: self._send_text_as_user("show my notes")),
            (
                "Current Time & Date",
                lambda: self._send_text_as_user("what is the time"),
            ),
        ]
        for label, cmd in quick_actions:
            ctk.CTkButton(
                quick_card,
                text=label,
                anchor="w",
                font=ctk.CTkFont(size=12),
                fg_color=SURFACE_ALT,
                hover_color="#1f2e47",
                text_color=TEXT_PRIMARY,
                border_color=BORDER,
                border_width=1,
                corner_radius=10,
                height=34,
                command=cmd,
            ).pack(fill="x", padx=12, pady=3)
        ctk.CTkFrame(quick_card, fg_color="transparent", height=8).pack()

        ctrl_card = self._card(right_col)
        ctrl_card.pack(fill="both", expand=True)
        self._card_title(ctrl_card, "CONTROLS")

        self.mute_button = ctk.CTkButton(
            ctrl_card,
            text="Mute Voice",
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color=SURFACE_ALT,
            hover_color="#1f2e47",
            border_color=BORDER_BRIGHT,
            border_width=1,
            text_color=TEXT_PRIMARY,
            corner_radius=10,
            height=34,
            command=self._toggle_mute,
        )
        self.mute_button.pack(fill="x", padx=12, pady=4)

        ctk.CTkButton(
            ctrl_card,
            text="Settings & Hotkey",
            font=ctk.CTkFont(size=12),
            fg_color=SURFACE_ALT,
            hover_color="#1f2e47",
            border_color=BORDER_BRIGHT,
            border_width=1,
            text_color=TEXT_PRIMARY,
            corner_radius=10,
            height=34,
            command=self._open_settings,
        ).pack(fill="x", padx=12, pady=4)

        ctk.CTkButton(
            ctrl_card,
            text="Emergency Stop",
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color=ROSE_SOFT,
            hover_color="#5c1629",
            border_color="#881337",
            text_color=ROSE,
            border_width=1,
            corner_radius=10,
            height=36,
            command=self._emergency_stop,
        ).pack(fill="x", padx=12, pady=(14, 8))

        # ---- Bottom Composer Dock ----
        dock = ctk.CTkFrame(
            self,
            fg_color=SURFACE,
            border_color=BORDER_BRIGHT,
            border_width=1,
            corner_radius=14,
        )
        dock.grid(row=2, column=0, sticky="ew", padx=12, pady=(6, 4))
        dock.grid_columnconfigure(1, weight=1)

        self.mic_button = ctk.CTkButton(
            dock,
            text="Talk to Divyaraj",
            width=168,
            height=38,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            fg_color=ACCENT_SOFT,
            hover_color="#134269",
            border_color=ACCENT,
            border_width=1,
            text_color=ACCENT,
            corner_radius=10,
            command=self._toggle_recording,
        )
        self.mic_button.grid(row=0, column=0, padx=(10, 6), pady=7)

        self.input_box = ctk.CTkTextbox(
            dock,
            height=38,
            wrap="word",
            fg_color=BG,
            border_color=BORDER,
            border_width=1,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12),
            corner_radius=10,
        )
        self.input_box.grid(row=0, column=1, sticky="ew", padx=4, pady=7)
        self.input_box.bind("<Return>", self._on_input_return)
        self.input_box.bind("<FocusIn>", self._clear_placeholder)
        self.input_box.bind("<FocusOut>", self._restore_placeholder)
        self._set_placeholder()

        self.send_button = ctk.CTkButton(
            dock,
            text="Send",
            width=84,
            height=38,
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color="#062033",
            corner_radius=10,
            command=self._send,
        )
        self.send_button.grid(row=0, column=2, padx=(6, 10), pady=7)

        # ---- Footer Status Bar ----
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=3, column=0, sticky="ew", padx=16, pady=(0, 6))
        footer.grid_columnconfigure(1, weight=1)

        self.status_label = ctk.CTkLabel(
            footer,
            text="● INITIALIZING",
            font=ctk.CTkFont(family="Consolas", size=10, weight="bold"),
            text_color=AMBER,
        )
        self.status_label.grid(row=0, column=0, sticky="w")

        self.retry_button = ctk.CTkButton(
            footer,
            text="Retry",
            width=72,
            height=22,
            font=ctk.CTkFont(size=11, weight="bold"),
            fg_color=AMBER_SOFT,
            hover_color="#4d3808",
            text_color=AMBER,
            corner_radius=6,
            command=self._retry,
        )

        self.footer_detail = ctk.CTkLabel(
            footer,
            text="",
            font=ctk.CTkFont(family="Consolas", size=10),
            text_color=TEXT_SUBTLE,
        )
        self.footer_detail.grid(row=0, column=2, sticky="e")

    def _card(self, parent: ctk.CTkBaseClass) -> ctk.CTkFrame:
        return ctk.CTkFrame(
            parent,
            fg_color=SURFACE,
            border_color=BORDER,
            border_width=1,
            corner_radius=14,
        )

    def _card_title(self, parent: ctk.CTkBaseClass, text: str) -> None:
        ctk.CTkLabel(
            parent,
            text=text,
            font=ctk.CTkFont(family="Consolas", size=9, weight="bold"),
            text_color=TEXT_SUBTLE,
            height=16,
        ).pack(anchor="w", padx=12, pady=(8, 4))

    def _metric_row(
        self, parent: ctk.CTkBaseClass, name: str
    ) -> tuple[ctk.CTkLabel, ctk.CTkProgressBar]:
        label = ctk.CTkLabel(
            parent,
            text=f"{name}: --",
            font=ctk.CTkFont(size=10),
            text_color=TEXT_BODY,
            height=16,
        )
        label.pack(anchor="w", padx=12, pady=(1, 1))
        bar = ctk.CTkProgressBar(
            parent,
            progress_color=ACCENT,
            fg_color=BG,
            height=6,
            corner_radius=4,
        )
        bar.set(0.0)
        bar.pack(fill="x", padx=12, pady=(0, 5))
        return label, bar

    def _set_nav(self, active: str) -> None:
        self._active_nav = active
        for key, btn in self._nav_buttons.items():
            if key == active:
                btn.configure(
                    fg_color=ACCENT_SOFT,
                    text_color=ACCENT,
                    hover_color="#134269",
                )
            else:
                btn.configure(
                    fg_color="transparent",
                    text_color=TEXT_MUTED,
                    hover_color=SURFACE_ALT,
                )

    def _render_welcome(self) -> None:
        self._add_message(
            "assistant",
            "Divyaraj Command Center is ready. Ask anything by voice or text, "
            "or pick a quick command on the right.",
        )

    def _clear_chat(self) -> None:
        for child in self.chat.winfo_children():
            child.destroy()
        self._render_welcome()

    def _set_placeholder(self) -> None:
        self.input_box.delete("1.0", "end")
        self.input_box.insert("1.0", PLACEHOLDER)
        self.input_box.configure(text_color=TEXT_SUBTLE)
        self._placeholder_active = True

    def _clear_placeholder(self, _event: object = None) -> None:
        if self._placeholder_active:
            self.input_box.delete("1.0", "end")
            self.input_box.configure(text_color=TEXT_PRIMARY)
            self._placeholder_active = False

    def _restore_placeholder(self, _event: object = None) -> None:
        if not self.input_box.get("1.0", "end-1c").strip():
            self._set_placeholder()

    def _on_chat_resize(self, event: tk.Event[tk.Misc]) -> None:
        new_wrap = max(280, min(720, int(event.width * 0.72)))
        if abs(new_wrap - self._chat_wrap) < 16:
            return
        self._chat_wrap = new_wrap
        for row in self.chat.winfo_children():
            for widget in row.winfo_children():
                for child in widget.winfo_children():
                    if isinstance(child, ctk.CTkLabel) and child.cget("wraplength"):
                        child.configure(wraplength=self._chat_wrap)

    def _animate_core(self) -> None:
        """Render a crisp, overlap-free animated ring in the hero banner."""
        if self.shutting_down:
            return
        try:
            w = self.core_canvas.winfo_width()
            h = self.core_canvas.winfo_height()
            if w > 20 and h > 20:
                self.core_canvas.delete("all")
                cx, cy = w / 2, h / 2
                r = min(cx, cy) - 8
                speed = 0.09 if self.busy or self.recording else 0.035
                self._core_angle = (self._core_angle + speed) % (2 * math.pi)
                self._pulse_phase = (self._pulse_phase + 0.12) % (2 * math.pi)

                accent = ACCENT
                if self.recording:
                    accent = ROSE
                elif self.busy:
                    accent = AMBER
                elif self.ollama_online is False:
                    accent = TEXT_SUBTLE
                elif self.setup_ready:
                    accent = EMERALD

                deg = math.degrees(self._core_angle)
                # Outer subtle track
                self.core_canvas.create_oval(
                    cx - r, cy - r, cx + r, cy + r, outline=BORDER_BRIGHT, width=2
                )
                # Rotating segmented arcs
                for offset in (0, 120, 240):
                    self.core_canvas.create_arc(
                        cx - r,
                        cy - r,
                        cx + r,
                        cy + r,
                        start=deg + offset,
                        extent=72,
                        style=tk.ARC,
                        outline=accent,
                        width=3,
                    )
                # Inner counter-rotating ring
                ir = r * 0.68
                for offset in (0, 180):
                    self.core_canvas.create_arc(
                        cx - ir,
                        cy - ir,
                        cx + ir,
                        cy + ir,
                        start=-deg * 1.4 + offset,
                        extent=110,
                        style=tk.ARC,
                        outline=ACCENT,
                        width=2,
                    )
                # Pulsing core orb
                amp = 0.08 if self.recording or self.busy else 0.04
                pulse = 1.0 + amp * math.sin(self._pulse_phase)
                cr = r * 0.34 * pulse
                self.core_canvas.create_oval(
                    cx - cr,
                    cy - cr,
                    cx + cr,
                    cy + cr,
                    fill=accent,
                    outline="",
                )
        except tk.TclError:
            return
        self._schedule(60, self._animate_core)

    def _tick_clock(self) -> None:
        if self.shutting_down:
            return
        try:
            self.clock_label.configure(
                text=datetime.now().strftime("%b %d  ·  %I:%M:%S %p")
            )
        except tk.TclError:
            return
        self._schedule(1000, self._tick_clock)

    def _tick_system_metrics(self) -> None:
        if self.shutting_down:
            return
        try:
            cpu = SystemMetrics.get_cpu_percent()
            ram = SystemMetrics.get_memory_percent()
            disk = SystemMetrics.get_disk_percent()
            self._update_metric(self.cpu_label, self.cpu_bar, "CPU", cpu)
            self._update_metric(self.ram_label, self.ram_bar, "Memory", ram)
            self._update_metric(self.disk_label, self.disk_bar, "Storage", disk)

            health = SystemMetrics.compute_health(cpu, ram, disk)
            if health is None:
                self.health_label.configure(
                    text="HEALTH: N/A (NON-WINDOWS)", text_color=TEXT_MUTED
                )
            elif health >= 45:
                self.health_label.configure(
                    text=f"● HEALTH: {health}% OPTIMAL", text_color=EMERALD
                )
            elif health >= 20:
                self.health_label.configure(
                    text=f"● HEALTH: {health}% MODERATE", text_color=AMBER
                )
            else:
                self.health_label.configure(
                    text=f"● HEALTH: {health}% HIGH LOAD", text_color=ROSE
                )
        except tk.TclError:
            return
        self._schedule(2000, self._tick_system_metrics)

    def _update_metric(
        self,
        label: ctk.CTkLabel,
        bar: ctk.CTkProgressBar,
        name: str,
        value: int | None,
    ) -> None:
        if value is None:
            label.configure(text=f"{name}: N/A")
            bar.set(0.0)
            bar.configure(progress_color=TEXT_SUBTLE)
        else:
            label.configure(text=f"{name}: {value}%")
            bar.set(value / 100.0)
            bar.configure(progress_color=_usage_color(value))

    def _refresh_hubs(self) -> None:
        ollama_text, ollama_color = (
            ("● ONLINE", EMERALD)
            if self.ollama_online is True
            else ("● OFFLINE", ROSE)
            if self.ollama_online is False
            else ("● CHECKING", AMBER)
        )
        tts_text, tts_color = (
            ("● MUTED", AMBER)
            if self.muted
            else ("● ON", EMERALD)
            if self.voice_enabled
            else ("● OFF", TEXT_SUBTLE)
        )
        mapping = {
            "ollama": (ollama_text, ollama_color),
            "whisper": (f"● {self.settings.whisper_model.upper()}", ACCENT),
            "tts": (tts_text, tts_color),
            "memory": ("● READY", EMERALD),
            "hotkey": (
                ("● ACTIVE", EMERALD)
                if self.hotkey_active
                else ("● UNAVAILABLE", TEXT_SUBTLE)
            ),
            "tray": (
                ("● ACTIVE", EMERALD)
                if self.tray is not None
                else ("● OFF", TEXT_SUBTLE)
            ),
        }
        for key, (text, color) in mapping.items():
            self._hub_labels[key].configure(text=text, text_color=color)

    def _refresh_intel(self) -> None:
        voice_mode = (
            "Muted" if self.muted else ("Enabled" if self.voice_enabled else "Disabled")
        )
        self.intel_label.configure(
            text=(
                f"Model     {self.settings.ollama_model}\n"
                f"Whisper   {self.settings.whisper_model}\n"
                f"Voice     {voice_mode}\n"
                f"Hotkey    {self.settings.global_hotkey}\n"
                "Privacy   100% Local"
            )
        )
        self.footer_detail.configure(
            text=f"Model: {self.settings.ollama_model}  |  "
            f"Hotkey: {self.settings.global_hotkey}  |  Local Mode"
        )

    def _set_status(
        self, label_text: str, color: str, bg: str, hero_title: str, hero_sub: str
    ) -> None:
        self.sys_status_badge.configure(text=label_text, text_color=color, fg_color=bg)
        self.status_label.configure(text=label_text, text_color=color)
        self.hero_title.configure(text=hero_title)
        self.hero_subtitle.configure(text=hero_sub)

    def _show_diagnostics(self) -> None:
        self._set_nav("core")
        summary = (
            f"System Diagnostics\n"
            f"• Model: {self.settings.ollama_model} (Ollama)\n"
            f"• Whisper STT: {self.settings.whisper_model} "
            f"({self.settings.stt_compute_type})\n"
            f"• Voice Output: {'Muted' if self.muted else self.voice_enabled}\n"
            f"• Global Hotkey: {self.settings.global_hotkey} "
            f"({'active' if self.hotkey_active else 'inactive'})\n"
            f"• System Tray: {'active' if self.tray is not None else 'inactive'}\n"
            f"• Database: {self.settings.database_path}"
        )
        self._add_message("assistant", summary)
        self._set_nav("command")

    def _send_text_as_user(self, text: str) -> None:
        if self.busy or not self.setup_ready:
            return
        self._stop_requested = False
        self._add_message("user", text)
        self._clear_retry()
        self.busy = True
        self._update_controls()
        self.controller.submit_text(text, speak=self._should_speak())

    def _emergency_stop(self) -> None:
        """Stop listening, clear queued turns, and reflect honest worker state."""
        was_recording = self.recording
        self.recording = False
        self._stop_requested = True
        self.controller.cancel_pending()
        self._clear_retry()
        if was_recording or self.busy:
            self._set_status(
                "● STOPPING",
                AMBER,
                AMBER_SOFT,
                "Stopping Active Operation",
                "Queued turns cleared. Waiting for the current step to finish.",
            )
            self._add_message(
                "assistant",
                "Stop requested. Voice capture halted and queued turns cleared.",
            )
        else:
            self._set_status(
                "● READY",
                EMERALD,
                EMERALD_SOFT,
                "Divyaraj Core Ready",
                "All systems idle. Ready for your next command.",
            )
            self._add_message("assistant", "All operations are already idle.")
        self._update_controls()

    def _add_message(self, role: str, text: str) -> None:
        """Append a clean modern chat card with timestamp and copy button."""
        is_user = role == "user"
        row = ctk.CTkFrame(self.chat, fg_color="transparent")
        row.pack(fill="x", padx=12, pady=6)

        bubble = ctk.CTkFrame(
            row,
            fg_color=ACCENT_SOFT if is_user else SURFACE_ALT,
            border_color="#1d4f78" if is_user else BORDER_BRIGHT,
            border_width=1,
            corner_radius=14,
        )
        bubble.pack(anchor="e" if is_user else "w", padx=4)

        hdr = ctk.CTkFrame(bubble, fg_color="transparent")
        hdr.pack(fill="x", padx=14, pady=(8, 2))
        ctk.CTkLabel(
            hdr,
            text="YOU" if is_user else "DIVYARAJ",
            font=ctk.CTkFont(family="Consolas", size=10, weight="bold"),
            text_color=ACCENT if is_user else EMERALD,
        ).pack(side="left")
        ctk.CTkLabel(
            hdr,
            text=datetime.now().strftime("%I:%M %p"),
            font=ctk.CTkFont(family="Consolas", size=9),
            text_color=TEXT_SUBTLE,
        ).pack(side="left", padx=(8, 0))

        if not is_user:
            ctk.CTkButton(
                hdr,
                text="Copy",
                width=42,
                height=18,
                font=ctk.CTkFont(size=9),
                fg_color="transparent",
                hover_color=BORDER_BRIGHT,
                text_color=TEXT_MUTED,
                corner_radius=4,
                command=lambda t=text: self._copy_text(t),
            ).pack(side="right", padx=(12, 0))

        ctk.CTkLabel(
            bubble,
            text=text,
            justify="left",
            anchor="w",
            wraplength=self._chat_wrap,
            font=ctk.CTkFont(size=13),
            text_color=TEXT_PRIMARY if is_user else TEXT_BODY,
        ).pack(anchor="w", padx=14, pady=(0, 10))

        self.after_idle(self._scroll_chat_bottom)

    def _scroll_chat_bottom(self) -> None:
        try:
            self.chat._parent_canvas.yview_moveto(1.0)
        except tk.TclError:
            pass

    def _copy_text(self, text: str) -> None:
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
            self.status_label.configure(text="● COPIED TO CLIPBOARD", text_color=ACCENT)
        except tk.TclError:
            pass

    def _send(self) -> None:
        if self.busy or not self.setup_ready or self._placeholder_active:
            return
        message = self.input_box.get("1.0", "end-1c").strip()
        if not message:
            return
        self.input_box.delete("1.0", "end")
        self._stop_requested = False
        self._add_message("user", message)
        self._clear_retry()
        self.busy = True
        self._update_controls()
        self.controller.submit_text(message, speak=self._should_speak())

    def _on_input_return(self, event: tk.Event[tk.Misc]) -> str | None:
        # Shift+Enter inserts a newline; bare Enter sends the message.
        if event.state & 0x1:
            return None
        self._send()
        return "break"

    def _send_shortcut(self, event: tk.Event[tk.Misc]) -> str:
        if event.keysym == "Return":
            self._send()
            return "break"
        return ""

    def _toggle_recording(self) -> None:
        if self.recording:
            self.recording = False
            self.controller.stop_voice()
            self._set_status(
                "● TRANSCRIBING",
                AMBER,
                AMBER_SOFT,
                "Transcribing Audio...",
                "Processing your voice locally with Whisper.",
            )
            self._update_controls()
            return
        if self.busy or not self.setup_ready:
            return
        self._stop_requested = False
        self.recording = True
        self.busy = True
        self._set_status(
            "● LISTENING",
            ROSE,
            ROSE_SOFT,
            "Listening...",
            "Speak naturally. Click Stop or press your hotkey when finished.",
        )
        self.controller.start_voice(speak=self._should_speak())
        self._update_controls()

    def _toggle_mute(self) -> None:
        self.muted = not self.muted
        self.mute_button.configure(text="Unmute Voice" if self.muted else "Mute Voice")
        self._refresh_hubs()
        self._refresh_intel()

    def _show_window(self) -> None:
        self.deiconify()
        self.lift()
        self.focus_force()

    def _should_speak(self) -> bool:
        return self.voice_enabled and not self.muted

    def _open_settings(self) -> None:
        """Open a single settings modal with live validation and Escape close."""
        if self.settings_window is not None and self.settings_window.winfo_exists():
            self.settings_window.lift()
            self.settings_window.focus_force()
            return

        window = ctk.CTkToplevel(self)
        window.title("Divyaraj Settings")
        window.geometry("460x490")
        window.configure(fg_color=BG)
        window.transient(self)
        window.grab_set()
        window.grid_columnconfigure(0, weight=1)
        self.settings_window = window

        def close() -> None:
            self.settings_window = None
            window.destroy()

        window.bind("<Escape>", lambda _e: close())
        window.protocol("WM_DELETE_WINDOW", close)

        ctk.CTkLabel(
            window,
            text="Preferences",
            font=ctk.CTkFont(family="Segoe UI", size=18, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w", padx=24, pady=(20, 4))
        ctk.CTkLabel(
            window,
            text="Changes save to your local .env file and apply immediately.",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_MUTED,
        ).grid(row=1, column=0, sticky="w", padx=24, pady=(0, 12))

        def field(row: int, title: str, value: str) -> ctk.CTkEntry:
            ctk.CTkLabel(
                window,
                text=title,
                text_color=ACCENT,
                font=ctk.CTkFont(size=11, weight="bold"),
            ).grid(row=row, column=0, sticky="w", padx=24, pady=(8, 3))
            entry = ctk.CTkEntry(
                window,
                fg_color=SURFACE,
                border_color=BORDER_BRIGHT,
                text_color=TEXT_PRIMARY,
                height=34,
                corner_radius=8,
            )
            entry.insert(0, value)
            entry.grid(row=row + 1, column=0, sticky="ew", padx=24)
            return entry

        model_entry = field(2, "Ollama model", self.settings.ollama_model)
        whisper_entry = field(
            4, "Whisper model (e.g. tiny, base)", self.settings.whisper_model
        )
        hotkey_entry = field(
            6, "Global hotkey (e.g. ctrl+space)", self.settings.global_hotkey
        )

        voice_switch = ctk.CTkSwitch(
            window,
            text="Voice replies (Piper TTS / pyttsx3)",
            text_color=TEXT_BODY,
            progress_color=ACCENT,
        )
        if self.voice_enabled:
            voice_switch.select()
        voice_switch.grid(row=8, column=0, sticky="w", padx=24, pady=(16, 6))

        startup_switch = ctk.CTkSwitch(
            window,
            text="Start with Windows",
            text_color=TEXT_BODY,
            progress_color=ACCENT,
        )
        if self.settings.start_with_windows:
            startup_switch.select()
        startup_switch.grid(row=9, column=0, sticky="w", padx=24, pady=(6, 14))

        def save() -> None:
            try:
                model_name = model_entry.get().strip()
                whisper_model = whisper_entry.get().strip()
                voice_enabled = bool(voice_switch.get())
                global_hotkey = hotkey_entry.get().strip()
                normalize_hotkey(global_hotkey)
                start_with_windows = bool(startup_switch.get())
                if start_with_windows or self.settings.start_with_windows:
                    set_start_with_windows(start_with_windows)
                save_desktop_settings(
                    model_name,
                    voice_enabled,
                    whisper_model,
                    self.settings.settings_path,
                    global_hotkey,
                    start_with_windows,
                )
            except (OSError, ValueError) as error:
                messagebox.showerror(
                    "Could not save settings", str(error), parent=window
                )
                return

            whisper_changed = whisper_model != self.settings.whisper_model
            self.settings = self.settings.model_copy(
                update={
                    "ollama_model": model_name,
                    "whisper_model": whisper_model,
                    "voice_enabled": voice_enabled,
                    "global_hotkey": global_hotkey,
                    "start_with_windows": start_with_windows,
                }
            )
            self.llm.model = model_name
            self.speech_to_text.settings = self.settings
            if whisper_changed and not self.recording:
                self.speech_to_text._model = None
            self.text_to_speech.settings = self.settings
            self.voice_enabled = voice_enabled
            self._restart_hotkey(show_error=True)
            self._refresh_hubs()
            self._refresh_intel()
            close()

        btns = ctk.CTkFrame(window, fg_color="transparent")
        btns.grid(row=10, column=0, sticky="ew", padx=24, pady=(6, 20))
        btns.grid_columnconfigure((0, 1), weight=1)
        ctk.CTkButton(
            btns,
            text="Cancel",
            fg_color=SURFACE_ALT,
            hover_color=BORDER_BRIGHT,
            text_color=TEXT_BODY,
            height=38,
            corner_radius=10,
            command=close,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 6))
        ctk.CTkButton(
            btns,
            text="Save Settings",
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color="#062033",
            font=ctk.CTkFont(weight="bold"),
            height=38,
            corner_radius=10,
            command=save,
        ).grid(row=0, column=1, sticky="ew", padx=(6, 0))

    def _poll_events(self) -> None:
        if self.shutting_down:
            return
        self._poll_setup_events()
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            if event.kind == "status":
                if event.text == "Idle":
                    self.busy = False
                    self.recording = False
                    self._stop_requested = False
                    if self.ollama_online is False:
                        self._set_status(
                            "● OFFLINE",
                            ROSE,
                            ROSE_SOFT,
                            "Ollama Offline",
                            "Start Ollama and click Retry to reconnect.",
                        )
                    else:
                        self._set_status(
                            "● READY",
                            EMERALD,
                            EMERALD_SOFT,
                            "Divyaraj Core Ready",
                            "All systems idle. Ready for your next command.",
                        )
                elif event.text == "Thinking":
                    self._set_status(
                        "● THINKING",
                        AMBER,
                        AMBER_SOFT,
                        "Thinking...",
                        f"Processing with {self.settings.ollama_model}.",
                    )
                elif event.text == "Listening":
                    self._set_status(
                        "● LISTENING",
                        ROSE,
                        ROSE_SOFT,
                        "Listening...",
                        "Speak naturally. Click Stop when done.",
                    )
                elif event.text == "Speaking":
                    self._set_status(
                        "● SPEAKING",
                        ACCENT,
                        ACCENT_SOFT,
                        "Speaking...",
                        "Delivering voice response locally.",
                    )
                else:
                    self.status_label.configure(
                        text=f"● {event.text.upper()}", text_color=ACCENT
                    )
                self._update_controls()
                self._refresh_hubs()
            elif event.kind == "transcript":
                self._add_message("user", event.text)
            elif event.kind == "reply":
                self.ollama_online = True
                self._add_message("assistant", event.text)
                self._refresh_hubs()
            elif event.kind == "error":
                self._add_message("assistant", event.text)
            elif event.kind == "offline":
                self.ollama_online = False
                self._add_message(
                    "assistant",
                    "I couldn't connect to Ollama. Start Ollama and make sure "
                    f"'{self.llm.model}' is installed, then click Retry.",
                )
                self._retry_job = event.retry_job
                self.retry_button.grid(row=0, column=1, padx=(12, 0), sticky="w")
                self._refresh_hubs()
            elif event.kind == "confirmation" and event.confirmation is not None:
                self._show_confirmation(event.confirmation)

        while True:
            try:
                action = self.runtime_events.get_nowait()
            except queue.Empty:
                break
            if action == "open":
                self._show_window()
            elif action == "toggle-mute":
                self._toggle_mute()
            elif action == "hotkey":
                self._show_window()
                if self.recording or not self.busy:
                    self._toggle_recording()
            elif action.startswith("tray-error:"):
                detail = action.removeprefix("tray-error:")
                self.tray = None
                self._refresh_hubs()
                self._add_message("assistant", f"System tray unavailable: {detail}")
            elif action == "quit":
                self._quit()
                return

        self._schedule(100, self._poll_events)

    def _begin_first_run_setup(self) -> None:
        if self.shutting_down:
            return
        if self.setup_thread is not None and self.setup_thread.is_alive():
            return
        self.setup_cancel.clear()
        self._show_setup_window()
        self._set_setup_progress("Checking Ollama and local speech models...", None)
        if self.setup_retry_button is not None:
            self.setup_retry_button.grid_remove()

        def run_setup() -> None:
            try:
                prepare_first_run(
                    self.settings,
                    lambda stage, text, percent: self.setup_events.put(
                        (stage, text, percent)
                    ),
                    self.setup_cancel,
                )
            except SetupCancelled:
                return
            except SetupError as error:
                self.setup_events.put(("error", str(error), None))
            except Exception as error:
                self.setup_events.put(
                    (
                        "error",
                        f"Setup failed unexpectedly: {error}",
                        None,
                    )
                )

        self.setup_thread = Thread(
            target=run_setup, name="divyaraj-first-run-setup", daemon=True
        )
        self.setup_thread.start()

    def _show_setup_window(self) -> None:
        if self.setup_window is not None and self.setup_window.winfo_exists():
            self.setup_window.deiconify()
            self.setup_window.lift()
            return
        window = ctk.CTkToplevel(self)
        window.title("Divyaraj Setup")
        window.geometry("480x250")
        window.configure(fg_color=BG)
        window.transient(self)
        window.grab_set()
        window.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            window,
            text="Initializing Divyaraj Core",
            font=ctk.CTkFont(size=18, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w", padx=24, pady=(22, 6))

        self.setup_label = ctk.CTkLabel(
            window,
            text="Checking Ollama...",
            wraplength=430,
            justify="left",
            text_color=TEXT_BODY,
        )
        self.setup_label.grid(row=1, column=0, sticky="ew", padx=24, pady=8)

        self.setup_progress = ctk.CTkProgressBar(
            window, mode="indeterminate", progress_color=ACCENT, fg_color=SURFACE
        )
        self.setup_progress.grid(row=2, column=0, sticky="ew", padx=24, pady=8)
        self.setup_progress.start()

        buttons = ctk.CTkFrame(window, fg_color="transparent")
        buttons.grid(row=3, column=0, sticky="ew", padx=24, pady=(12, 20))
        buttons.grid_columnconfigure((0, 1, 2), weight=1)

        ctk.CTkButton(
            buttons,
            text="Download Ollama",
            fg_color=SURFACE_ALT,
            hover_color=BORDER_BRIGHT,
            command=lambda: webbrowser.open(OLLAMA_DOWNLOAD_URL),
        ).grid(row=0, column=0, padx=(0, 6))

        self.setup_retry_button = ctk.CTkButton(
            buttons,
            text="Retry",
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color="#062033",
            command=self._begin_first_run_setup,
        )
        self.setup_retry_button.grid(row=0, column=1, padx=6)
        self.setup_retry_button.grid_remove()

        ctk.CTkButton(
            buttons,
            text="Quit",
            fg_color=ROSE_SOFT,
            hover_color="#5c1629",
            text_color=ROSE,
            command=self._quit,
        ).grid(row=0, column=2, padx=(6, 0))

        window.protocol("WM_DELETE_WINDOW", self._quit)
        self.setup_window = window

    def _poll_setup_events(self) -> None:
        while True:
            try:
                stage, text, percent = self.setup_events.get_nowait()
            except queue.Empty:
                return
            if stage == "error":
                self._set_setup_progress(text, None)
                if (
                    self.setup_progress is not None
                    and self.setup_progress.winfo_exists()
                ):
                    self.setup_progress.stop()
                if (
                    self.setup_retry_button is not None
                    and self.setup_retry_button.winfo_exists()
                ):
                    self.setup_retry_button.grid(row=0, column=1, padx=6, sticky="ew")
                self.setup_ready = False
                self.ollama_online = False
                self._set_status(
                    "● SETUP NEEDED",
                    ROSE,
                    ROSE_SOFT,
                    "Setup Required",
                    text,
                )
                self._refresh_hubs()
            elif stage == "complete":
                self.setup_ready = True
                self.ollama_online = True
                if (
                    self.setup_progress is not None
                    and self.setup_progress.winfo_exists()
                ):
                    self.setup_progress.stop()
                if (
                    self.setup_window is not None
                    and self.setup_window.winfo_exists()
                ):
                    self.setup_window.grab_release()
                    self.setup_window.destroy()
                self.setup_window = None
                self._set_status(
                    "● READY",
                    EMERALD,
                    EMERALD_SOFT,
                    "Divyaraj Core Ready",
                    "All local services online. Ready for your command.",
                )
                self._update_controls()
                self._refresh_hubs()
            else:
                self._set_setup_progress(text, percent)

    def _set_setup_progress(self, text: str, percent: float | None) -> None:
        if self.setup_label is not None and self.setup_label.winfo_exists():
            self.setup_label.configure(text=text)
        bar = self.setup_progress
        if bar is None or not bar.winfo_exists():
            return
        if percent is None:
            bar.configure(mode="indeterminate")
            bar.start()
        else:
            bar.stop()
            bar.configure(mode="determinate")
            bar.set(max(0.0, min(1.0, percent / 100)))

    def _show_confirmation(self, request: ConfirmationRequest) -> None:
        dialog = ctk.CTkToplevel(self)
        dialog.title("Confirm Action")
        dialog.geometry("420x200")
        dialog.configure(fg_color=BG)
        dialog.transient(self)
        dialog.grab_set()

        ctk.CTkLabel(
            dialog,
            text=f"Allow '{request.tool.name}' to run?",
            wraplength=370,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=15, weight="bold"),
        ).pack(padx=24, pady=(24, 8))
        ctk.CTkLabel(
            dialog,
            text=str(getattr(request.tool, "description", ""))[:120],
            wraplength=370,
            text_color=TEXT_MUTED,
            font=ctk.CTkFont(size=11),
        ).pack(padx=24, pady=(0, 20))

        actions = ctk.CTkFrame(dialog, fg_color="transparent")
        actions.pack()

        def decide(approved: bool) -> None:
            self.controller.resolve_confirmation(request, approved)
            dialog.destroy()

        ctk.CTkButton(
            actions,
            text="Deny",
            width=110,
            height=36,
            fg_color=SURFACE_ALT,
            hover_color=BORDER_BRIGHT,
            text_color=TEXT_BODY,
            corner_radius=10,
            command=lambda: decide(False),
        ).pack(side="left", padx=8)

        ctk.CTkButton(
            actions,
            text="Approve",
            width=110,
            height=36,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color="#062033",
            font=ctk.CTkFont(weight="bold"),
            corner_radius=10,
            command=lambda: decide(True),
        ).pack(side="left", padx=8)

        dialog.bind("<Escape>", lambda _e: decide(False))
        dialog.protocol("WM_DELETE_WINDOW", lambda: decide(False))

    def _retry(self) -> None:
        if self._retry_job is None:
            return
        job = self._retry_job
        self._retry_job = None
        self.retry_button.grid_remove()
        self.busy = True
        self._set_status(
            "● THINKING",
            AMBER,
            AMBER_SOFT,
            "Retrying...",
            f"Reconnecting to {self.settings.ollama_model}.",
        )
        self.controller.retry(job)
        self._update_controls()

    def _clear_retry(self) -> None:
        self._retry_job = None
        self.retry_button.grid_remove()

    def _update_controls(self) -> None:
        enabled = self.setup_ready and not self.busy
        self.send_button.configure(state="normal" if enabled else "disabled")
        if self.recording:
            self.mic_button.configure(
                text="Stop Listening",
                fg_color=ROSE_SOFT,
                hover_color="#5c1629",
                text_color=ROSE,
                border_color=ROSE,
                state="normal",
            )
        else:
            self.mic_button.configure(
                text="Talk to Divyaraj",
                fg_color=ACCENT_SOFT,
                hover_color="#134269",
                text_color=ACCENT,
                border_color=ACCENT,
                state="normal" if enabled else "disabled",
            )

    def _minimize_to_tray(self) -> None:
        if self.tray is None:
            self._quit()
            return
        self.withdraw()

    def _quit(self) -> None:
        if self.shutting_down:
            return
        self.shutting_down = True
        for tid in self._timer_ids:
            try:
                self.after_cancel(tid)
            except tk.TclError:
                pass
        self._timer_ids.clear()
        self.setup_cancel.set()
        if self.setup_thread is not None:
            self.setup_thread.join(timeout=2)
        if self.hotkey is not None:
            self.hotkey.stop()
            self.hotkey = None
        self.confirmations.close()
        self.controller.close()
        if self.tray is not None:
            self.tray.stop()
            self.tray = None
        if self.instance_guard is not None:
            self.instance_guard.close()
        self.destroy()


def run_desktop(settings: Settings | None = None) -> None:
    """Start desktop app with single-instance protection."""
    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("blue")
    runtime_events: SimpleQueue[str] = SimpleQueue()
    instance_guard = SingleInstanceGuard(on_show=lambda: runtime_events.put("open"))
    if not instance_guard.start():
        return
    try:
        window = DesktopWindow(
            settings or load_settings(), runtime_events, instance_guard
        )
        window.mainloop()
    finally:
        instance_guard.close()
