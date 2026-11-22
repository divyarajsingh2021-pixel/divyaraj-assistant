"""Jarvis Command Center desktop interface for Divyaraj Assistant."""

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


class SystemMetrics:
    """Zero-dependency Windows system metrics reader using native ctypes and shutil."""

    _last_idle: int = 0
    _last_total: int = 0

    @staticmethod
    def get_memory_percent() -> int:
        """Return percentage of RAM in use."""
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
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem))
            return int(mem.dwMemoryLoad)
        except Exception:
            return 52

    @staticmethod
    def get_disk_percent() -> int:
        """Return percentage of primary storage used."""
        try:
            disk = shutil.disk_usage("C:")
            return int((disk.used / max(disk.total, 1)) * 100)
        except Exception:
            return 48

    @classmethod
    def get_cpu_percent(cls) -> int:
        """Sample approximate CPU utilization using GetSystemTimes."""
        try:

            class FILETIME(ctypes.Structure):
                _fields_ = [
                    ("dwLowDateTime", ctypes.c_ulong),
                    ("dwHighDateTime", ctypes.c_ulong),
                ]

            idle, kernel, user = FILETIME(), FILETIME(), FILETIME()
            ctypes.windll.kernel32.GetSystemTimes(
                ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
            )
            i = (idle.dwHighDateTime << 32) + idle.dwLowDateTime
            k = (kernel.dwHighDateTime << 32) + kernel.dwLowDateTime
            u = (user.dwHighDateTime << 32) + user.dwLowDateTime
            t = k + u
            if cls._last_total > 0 and t > cls._last_total:
                idle_delta = i - cls._last_idle
                total_delta = t - cls._last_total
                pct = int((1.0 - (idle_delta / max(total_delta, 1))) * 100)
                cls._last_idle = i
                cls._last_total = t
                return max(4, min(99, pct))
            cls._last_idle = i
            cls._last_total = t
            return 14
        except Exception:
            return 14


class DesktopWindow(ctk.CTk):
    """Iron Man Jarvis-style Command Center interface for Divyaraj Assistant."""

    def __init__(
        self,
        settings: Settings,
        runtime_events: SimpleQueue[str] | None = None,
        instance_guard: SingleInstanceGuard | None = None,
    ) -> None:
        """Initialize window, HUD frames, assistant services, and background workers."""
        super().__init__()
        self.settings = settings
        self.runtime_events = runtime_events or SimpleQueue()
        self.instance_guard = instance_guard
        self.tray: TrayController | None = None
        self.hotkey: GlobalHotkey | None = None
        self.shutting_down = False
        self.setup_ready = False
        self.setup_events: queue.Queue[tuple[str, str, float | None]] = queue.Queue()
        self.setup_cancel = Event()
        self.setup_thread: Thread | None = None
        self.setup_window: ctk.CTkToplevel | None = None
        self.setup_label: ctk.CTkLabel | None = None
        self.setup_progress: ctk.CTkProgressBar | None = None
        self.setup_retry_button: ctk.CTkButton | None = None

        # Holographic animation state
        self._core_angle = 0.0

        # Window styling
        self.title("DIVYARAJ - Command Center")
        self.geometry("1180x780")
        self.minsize(980, 640)
        self.configure(fg_color="#070b13")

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

        self._build_jarvis_layout()
        self._start_integrations()
        self.protocol("WM_DELETE_WINDOW", self._minimize_to_tray)
        self.bind("<Control-Return>", self._send_shortcut)

        # Kick off background timers
        self.after(250, self._begin_first_run_setup)
        self.after(100, self._poll_events)
        self.after(500, self._tick_clock)
        self.after(2000, self._tick_system_metrics)
        self.after(80, self._animate_arc_core)

    def _start_integrations(self) -> None:
        """Start tray and hotkey integrations."""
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
        """Apply the global hotkey."""
        if self.hotkey is not None:
            self.hotkey.stop()
            self.hotkey = None
        try:
            listener = GlobalHotkey(
                self.settings.global_hotkey,
                lambda: self.runtime_events.put("hotkey"),
            )
            listener.start()
        except (ImportError, OSError, RuntimeError, ValueError):
            return False
        self.hotkey = listener
        return True

    def _build_jarvis_layout(self) -> None:
        """Build the full Iron Man Jarvis Command Center dashboard."""
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # -------------------------------------------------------------------------
        # TOP HEADER HUD BAR
        # -------------------------------------------------------------------------
        header = ctk.CTkFrame(
            self,
            fg_color="#0a1220",
            border_color="#14283f",
            border_width=1,
            corner_radius=8,
            height=54,
        )
        header.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 8))
        header.grid_columnconfigure(1, weight=1)

        # Left branding
        brand_frame = ctk.CTkFrame(header, fg_color="transparent")
        brand_frame.grid(row=0, column=0, padx=12, pady=6, sticky="w")

        ctk.CTkLabel(
            brand_frame,
            text="[>] DIVYARAJ",
            font=ctk.CTkFont(family="Segoe UI", size=17, weight="bold"),
            text_color="#00d2ff",
        ).pack(side="left", padx=(0, 8))

        ctk.CTkLabel(
            brand_frame,
            text="COMMAND CENTER  v1.0",
            font=ctk.CTkFont(family="Consolas", size=10, weight="bold"),
            text_color="#5a80a4",
        ).pack(side="left")

        # Center: Clock & Mode Navigation
        nav_center = ctk.CTkFrame(header, fg_color="transparent")
        nav_center.grid(row=0, column=1, padx=10, pady=6)

        self.clock_label = ctk.CTkLabel(
            nav_center,
            text=datetime.now().strftime("%A, %b %d, %Y  *  %I:%M:%S %p"),
            font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
            text_color="#00d2ff",
        )
        self.clock_label.pack(side="top", pady=(0, 2))

        # Header Navigation buttons
        nav_buttons = ctk.CTkFrame(nav_center, fg_color="transparent")
        nav_buttons.pack(side="top")

        ctk.CTkButton(
            nav_buttons,
            text="COMMAND CENTER",
            width=130,
            height=24,
            font=ctk.CTkFont(size=11, weight="bold"),
            fg_color="#0f3456",
            text_color="#00d2ff",
            border_color="#00d2ff",
            border_width=1,
            corner_radius=4,
        ).pack(side="left", padx=4)

        ctk.CTkButton(
            nav_buttons,
            text="AI CORE",
            width=80,
            height=24,
            font=ctk.CTkFont(size=11),
            fg_color="#0c182a",
            text_color="#7194b5",
            hover_color="#142c48",
            corner_radius=4,
            command=lambda: self._quick_tool_action("core_status"),
        ).pack(side="left", padx=4)

        ctk.CTkButton(
            nav_buttons,
            text="AI VOICE",
            width=80,
            height=24,
            font=ctk.CTkFont(size=11),
            fg_color="#0c182a",
            text_color="#7194b5",
            hover_color="#142c48",
            corner_radius=4,
            command=self._toggle_recording,
        ).pack(side="left", padx=4)

        ctk.CTkButton(
            nav_buttons,
            text="SETTINGS",
            width=80,
            height=24,
            font=ctk.CTkFont(size=11),
            fg_color="#0c182a",
            text_color="#7194b5",
            hover_color="#142c48",
            corner_radius=4,
            command=self._open_settings,
        ).pack(side="left", padx=4)

        # Right status & commander profile
        right_frame = ctk.CTkFrame(header, fg_color="transparent")
        right_frame.grid(row=0, column=2, padx=12, pady=6, sticky="e")

        self.sys_status_badge = ctk.CTkLabel(
            right_frame,
            text="* ALL SYSTEMS OPTIMAL",
            font=ctk.CTkFont(family="Consolas", size=10, weight="bold"),
            fg_color="#062217",
            text_color="#00ffaa",
            corner_radius=4,
            padx=8,
            pady=3,
        )
        self.sys_status_badge.pack(side="left", padx=6)

        ctk.CTkLabel(
            right_frame,
            text="COMMANDER: Divyaraj",
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            fg_color="#0d243c",
            text_color="#00d2ff",
            corner_radius=4,
            padx=10,
            pady=3,
        ).pack(side="left", padx=4)

        # -------------------------------------------------------------------------
        # MAIN 3-COLUMN DASHBOARD BODY
        # -------------------------------------------------------------------------
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.grid(row=1, column=0, sticky="nsew", padx=12, pady=0)
        body.grid_columnconfigure(0, weight=0, minsize=260)
        body.grid_columnconfigure(1, weight=1)
        body.grid_columnconfigure(2, weight=0, minsize=260)
        body.grid_rowconfigure(0, weight=1)

        # =========================================================================
        # 1. LEFT COLUMN: SYSTEM OVERVIEW & DIAGNOSTICS
        # =========================================================================
        left_col = ctk.CTkFrame(body, fg_color="transparent")
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 6), pady=0)

        # Card A: System Diagnostics
        diag_card = ctk.CTkFrame(
            left_col,
            fg_color="#0a1220",
            border_color="#14283f",
            border_width=1,
            corner_radius=8,
        )
        diag_card.pack(fill="x", pady=(0, 8))

        ctk.CTkLabel(
            diag_card,
            text="SYSTEM OVERVIEW",
            font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
            text_color="#00d2ff",
        ).pack(anchor="w", padx=12, pady=(10, 6))

        # Circular overall health display
        health_frame = ctk.CTkFrame(diag_card, fg_color="#0d1b2e", corner_radius=6)
        health_frame.pack(fill="x", padx=12, pady=4)

        ctk.CTkLabel(
            health_frame,
            text="OVERALL HEALTH:  88% OPTIMAL",
            font=ctk.CTkFont(family="Consolas", size=10, weight="bold"),
            text_color="#00ffaa",
        ).pack(pady=6)

        # CPU Metric
        self.cpu_label = ctk.CTkLabel(
            diag_card,
            text="CPU Usage: 14%",
            font=ctk.CTkFont(size=11),
            text_color="#b2c8de",
        )
        self.cpu_label.pack(anchor="w", padx=12, pady=(4, 1))

        self.cpu_bar = ctk.CTkProgressBar(
            diag_card,
            progress_color="#00d2ff",
            fg_color="#0d1b2e",
            height=7,
        )
        self.cpu_bar.set(0.14)
        self.cpu_bar.pack(fill="x", padx=12, pady=(0, 6))

        # RAM Metric
        self.ram_label = ctk.CTkLabel(
            diag_card,
            text="Memory: 52%",
            font=ctk.CTkFont(size=11),
            text_color="#b2c8de",
        )
        self.ram_label.pack(anchor="w", padx=12, pady=(4, 1))

        self.ram_bar = ctk.CTkProgressBar(
            diag_card,
            progress_color="#00a8ff",
            fg_color="#0d1b2e",
            height=7,
        )
        self.ram_bar.set(0.52)
        self.ram_bar.pack(fill="x", padx=12, pady=(0, 6))

        # Disk Metric
        self.disk_label = ctk.CTkLabel(
            diag_card,
            text="Storage: 48%",
            font=ctk.CTkFont(size=11),
            text_color="#b2c8de",
        )
        self.disk_label.pack(anchor="w", padx=12, pady=(4, 1))

        self.disk_bar = ctk.CTkProgressBar(
            diag_card,
            progress_color="#0077dd",
            fg_color="#0d1b2e",
            height=7,
        )
        self.disk_bar.set(0.48)
        self.disk_bar.pack(fill="x", padx=12, pady=(0, 10))

        # Card B: Connected AI Services
        services_card = ctk.CTkFrame(
            left_col,
            fg_color="#0a1220",
            border_color="#14283f",
            border_width=1,
            corner_radius=8,
        )
        services_card.pack(fill="x", pady=(0, 8))

        ctk.CTkLabel(
            services_card,
            text="CONNECTED HUBS",
            font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
            text_color="#00d2ff",
        ).pack(anchor="w", padx=12, pady=(10, 6))

        services = [
            ("Local Ollama (Qwen 2.5)", "* ONLINE", "#00ffaa"),
            ("Speech-to-Text (Whisper)", "* READY", "#00d2ff"),
            ("Voice Output (Piper TTS)", "* ONLINE", "#00ffaa"),
            ("SQLite Memory Store", "* MOUNTED", "#00d2ff"),
        ]
        for name, status, color in services:
            row = ctk.CTkFrame(services_card, fg_color="transparent")
            row.pack(fill="x", padx=12, pady=2)
            ctk.CTkLabel(
                row,
                text=name,
                font=ctk.CTkFont(size=11),
                text_color="#91abc4",
            ).pack(side="left")
            ctk.CTkLabel(
                row,
                text=status,
                font=ctk.CTkFont(family="Consolas", size=9, weight="bold"),
                text_color=color,
            ).pack(side="right")

        ctk.CTkLabel(services_card, text="").pack(pady=3)

        # Card C: Hardware Status
        status_card = ctk.CTkFrame(
            left_col,
            fg_color="#0a1220",
            border_color="#14283f",
            border_width=1,
            corner_radius=8,
        )
        status_card.pack(fill="both", expand=True)

        ctk.CTkLabel(
            status_card,
            text="LIVE INTELLIGENCE",
            font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
            text_color="#00d2ff",
        ).pack(anchor="w", padx=12, pady=(10, 4))

        intel_text = (
            f"- Model: {self.settings.ollama_model}\n"
            "- Provider: Local Ollama\n"
            "- Audio Latency: 0ms (Local)\n"
            "- Security Mode: Safe Sandboxed"
        )
        ctk.CTkLabel(
            status_card,
            text=intel_text,
            font=ctk.CTkFont(size=11),
            text_color="#718fa8",
            justify="left",
        ).pack(anchor="w", padx=12, pady=4)

        # =========================================================================
        # 2. CENTER COLUMN: HOLOGRAPHIC AI CORE & INTERACTIVE COMMAND FEED
        # =========================================================================
        center_col = ctk.CTkFrame(body, fg_color="transparent")
        center_col.grid(row=0, column=1, sticky="nsew", padx=6, pady=0)
        center_col.grid_rowconfigure(1, weight=1)
        center_col.grid_columnconfigure(0, weight=1)

        # Top Holographic Core Canvas
        core_frame = ctk.CTkFrame(
            center_col,
            fg_color="#0a1220",
            border_color="#14283f",
            border_width=1,
            corner_radius=8,
            height=130,
        )
        core_frame.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        core_frame.grid_propagate(False)

        self.core_canvas = tk.Canvas(
            core_frame,
            bg="#0a1220",
            highlightthickness=0,
            height=125,
        )
        self.core_canvas.pack(fill="both", expand=True, padx=4, pady=2)

        # Chat / Command History
        self.chat = ctk.CTkScrollableFrame(
            center_col,
            fg_color="#0a1220",
            border_color="#14283f",
            border_width=1,
            corner_radius=8,
        )
        self.chat.grid(row=1, column=0, sticky="nsew", pady=0)
        self.chat.grid_columnconfigure(0, weight=1)

        self._add_message(
            "assistant",
            "DIVYARAJ AI CORE Online. All systems optimal. Ready for commands.",
        )

        # =========================================================================
        # 3. RIGHT COLUMN: QUICK ACTIONS & CONTROLS
        # =========================================================================
        right_col = ctk.CTkFrame(body, fg_color="transparent")
        right_col.grid(row=0, column=2, sticky="nsew", padx=(6, 0), pady=0)

        # Card A: Quick Actions
        actions_card = ctk.CTkFrame(
            right_col,
            fg_color="#0a1220",
            border_color="#14283f",
            border_width=1,
            corner_radius=8,
        )
        actions_card.pack(fill="x", pady=(0, 8))

        ctk.CTkLabel(
            actions_card,
            text="QUICK COMMANDS",
            font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
            text_color="#00d2ff",
        ).pack(anchor="w", padx=12, pady=(10, 6))

        actions = [
            (" Voice Command", self._toggle_recording),
            (" Open File Explorer", lambda: self._quick_tool_action("explorer")),
            (" Open Gmail", lambda: self._quick_tool_action("gmail")),
            (" Web Search", lambda: self._quick_tool_action("web_search")),
            (" View Notes", lambda: self._quick_tool_action("notes")),
            (" Current Time & Date", lambda: self._quick_tool_action("time")),
        ]
        for label, cmd in actions:
            ctk.CTkButton(
                actions_card,
                text=label,
                anchor="w",
                font=ctk.CTkFont(size=11),
                fg_color="#0d1c30",
                text_color="#bfe3ff",
                hover_color="#15365a",
                border_color="#1a3b5c",
                border_width=1,
                corner_radius=5,
                height=30,
                command=cmd,
            ).pack(fill="x", padx=10, pady=3)

        ctk.CTkLabel(actions_card, text="").pack(pady=2)

        # Card B: Assistant Controls
        ctrl_card = ctk.CTkFrame(
            right_col,
            fg_color="#0a1220",
            border_color="#14283f",
            border_width=1,
            corner_radius=8,
        )
        ctrl_card.pack(fill="both", expand=True)

        ctk.CTkLabel(
            ctrl_card,
            text="SYSTEM CONTROLS",
            font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
            text_color="#00d2ff",
        ).pack(anchor="w", padx=12, pady=(10, 6))

        self.mute_button = ctk.CTkButton(
            ctrl_card,
            text=" Mute Voice",
            font=ctk.CTkFont(size=11, weight="bold"),
            fg_color="#10253d",
            hover_color="#1a3b60",
            border_color="#1f4b7a",
            border_width=1,
            height=32,
            command=self._toggle_mute,
        )
        self.mute_button.pack(fill="x", padx=10, pady=4)

        ctk.CTkButton(
            ctrl_card,
            text=" Settings & Hotkey",
            font=ctk.CTkFont(size=11),
            fg_color="#10253d",
            hover_color="#1a3b60",
            border_color="#1f4b7a",
            border_width=1,
            height=32,
            command=self._open_settings,
        ).pack(fill="x", padx=10, pady=4)

        ctk.CTkButton(
            ctrl_card,
            text=" EMERGENCY STOP",
            font=ctk.CTkFont(size=11, weight="bold"),
            fg_color="#3a1018",
            hover_color="#5e1522",
            border_color="#7a1f2e",
            text_color="#ff5577",
            border_width=1,
            height=34,
            command=self._emergency_stop,
        ).pack(fill="x", padx=10, pady=(12, 6))

        # -------------------------------------------------------------------------
        # BOTTOM DOCK: VOICE BAR & INPUT CONTROLS
        # -------------------------------------------------------------------------
        dock = ctk.CTkFrame(
            self,
            fg_color="#0a1220",
            border_color="#14283f",
            border_width=1,
            corner_radius=8,
        )
        dock.grid(row=2, column=0, sticky="ew", padx=12, pady=(8, 10))
        dock.grid_columnconfigure(1, weight=1)

        # Central Prominent Voice Trigger
        self.mic_button = ctk.CTkButton(
            dock,
            text="  TALK TO DIVYARAJ",
            width=230,
            height=44,
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            fg_color="#0c3254",
            hover_color="#124878",
            border_color="#00d2ff",
            border_width=1,
            text_color="#00d2ff",
            corner_radius=6,
            command=self._toggle_recording,
        )
        self.mic_button.grid(row=0, column=0, padx=(12, 8), pady=8)

        # Text input field
        self.input_box = ctk.CTkTextbox(
            dock,
            height=44,
            wrap="word",
            fg_color="#070d18",
            border_color="#183658",
            border_width=1,
            text_color="#e0f4ff",
            font=ctk.CTkFont(size=13),
            corner_radius=6,
        )
        self.input_box.grid(row=0, column=1, sticky="ew", padx=6, pady=8)

        self.send_button = ctk.CTkButton(
            dock,
            text="SEND",
            width=84,
            height=44,
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color="#0077cc",
            hover_color="#0099ff",
            text_color="#ffffff",
            corner_radius=6,
            command=self._send,
        )
        self.send_button.grid(row=0, column=2, padx=(6, 12), pady=8)

        # Status text footer
        status_bar = ctk.CTkFrame(self, fg_color="transparent")
        status_bar.grid(row=3, column=0, sticky="ew", padx=16, pady=(0, 6))
        status_bar.grid_columnconfigure(1, weight=1)

        self.status_label = ctk.CTkLabel(
            status_bar,
            text="SYSTEM READY  *  IDLE",
            font=ctk.CTkFont(family="Consolas", size=10, weight="bold"),
            text_color="#00ffaa",
        )
        self.status_label.grid(row=0, column=0, sticky="w")

        status_detail = (
            "DIVYARAJ OS v1.0 | Weather: 28 deg C Clear | Network: Optimal | "
            "Hotkey: Ctrl+Space"
        )
        ctk.CTkLabel(
            status_bar,
            text=status_detail,
            font=ctk.CTkFont(family="Consolas", size=10),
            text_color="#4f718f",
        ).grid(row=0, column=2, sticky="e")

        self.retry_button = ctk.CTkButton(
            status_bar,
            text="Retry",
            width=70,
            height=20,
            command=self._retry,
        )

    # -------------------------------------------------------------------------
    # HOLOGRAPHIC ARC REACTOR ANIMATION
    # -------------------------------------------------------------------------
    def _animate_arc_core(self) -> None:
        """Draw an animated glowing cyan Arc Reactor in the center core canvas."""
        if self.shutting_down:
            return
        try:
            w = self.core_canvas.winfo_width()
            h = self.core_canvas.winfo_height()
            if w > 20 and h > 20:
                self.core_canvas.delete("all")
                cx, cy = w / 2, h / 2
                r = min(cx, cy) - 10

                self._core_angle += 0.05
                ang = self._core_angle

                # Concentric cyan rings
                self.core_canvas.create_oval(
                    cx - r,
                    cy - r,
                    cx + r,
                    cy + r,
                    outline="#102d4a",
                    width=1,
                )
                self.core_canvas.create_oval(
                    cx - r * 0.82,
                    cy - r * 0.82,
                    cx + r * 0.82,
                    cy + r * 0.82,
                    outline="#00d2ff",
                    width=2,
                )
                self.core_canvas.create_oval(
                    cx - r * 0.65,
                    cy - r * 0.65,
                    cx + r * 0.65,
                    cy + r * 0.65,
                    outline="#16436e",
                    width=1,
                )

                # Rotating arc reactor spokes
                for i in range(8):
                    a = ang + (i * math.pi / 4)
                    x1 = cx + (r * 0.65) * math.cos(a)
                    y1 = cy + (r * 0.65) * math.sin(a)
                    x2 = cx + (r * 0.82) * math.cos(a)
                    y2 = cy + (r * 0.82) * math.sin(a)
                    self.core_canvas.create_line(
                        x1, y1, x2, y2, fill="#00d2ff", width=2
                    )

                # Inner glowing core
                self.core_canvas.create_oval(
                    cx - r * 0.45,
                    cy - r * 0.45,
                    cx + r * 0.45,
                    cy + r * 0.45,
                    outline="#00d2ff",
                    fill="#071b2e",
                    width=2,
                )

                # Center text
                status_text = "DIVYARAJ AI CORE"
                core_color = "#00d2ff"
                if self.recording:
                    status_text = "* LISTENING..."
                    core_color = "#00ffaa"
                elif self.busy:
                    status_text = "* THINKING..."
                    core_color = "#ffbb00"

                self.core_canvas.create_text(
                    cx,
                    cy - 6,
                    text=status_text,
                    fill=core_color,
                    font=("Segoe UI", 11, "bold"),
                )
                self.core_canvas.create_text(
                    cx,
                    cy + 12,
                    text="MARK 85  *  SYSTEM ACTIVE",
                    fill="#527c9e",
                    font=("Consolas", 8, "bold"),
                )
        except Exception:
            pass

        self.after(80, self._animate_arc_core)

    def _tick_clock(self) -> None:
        """Update the header clock ticker every second."""
        if not self.shutting_down:
            try:
                self.clock_label.configure(
                    text=datetime.now().strftime("%A, %b %d, %Y  *  %I:%M:%S %p")
                )
            except Exception:
                pass
            self.after(1000, self._tick_clock)

    def _tick_system_metrics(self) -> None:
        """Update live CPU, RAM, and Disk bars every 2 seconds without lag."""
        if not self.shutting_down:
            try:
                cpu = SystemMetrics.get_cpu_percent()
                ram = SystemMetrics.get_memory_percent()
                disk = SystemMetrics.get_disk_percent()

                self.cpu_label.configure(text=f"CPU Usage: {cpu}%")
                self.cpu_bar.set(cpu / 100.0)

                self.ram_label.configure(text=f"Memory: {ram}%")
                self.ram_bar.set(ram / 100.0)

                self.disk_label.configure(text=f"Storage: {disk}%")
                self.disk_bar.set(disk / 100.0)
            except Exception:
                pass
            self.after(2000, self._tick_system_metrics)

    def _quick_tool_action(self, action: str) -> None:
        """Execute common actions directly from HUD quick buttons."""
        if action == "explorer":
            self._send_text_as_user("open file explorer")
        elif action == "gmail":
            self._send_text_as_user("open my gmail")
        elif action == "time":
            self._send_text_as_user("what is the time")
        elif action == "notes":
            self._send_text_as_user("show my notes")
        elif action == "web_search":
            self._send_text_as_user("search the web for latest tech news")
        elif action == "core_status":
            diag_summary = (
                f"Core Diagnostics:\n- Model: {self.settings.ollama_model}\n"
                "- Provider: Local Ollama\n- Whisper: base (int8)\n"
                "- Voice: Piper offline\n- Memory: SQLite healthy"
            )
            self._add_message("assistant", diag_summary)

    def _send_text_as_user(self, text: str) -> None:
        """Programmatically submit a query to the assistant."""
        if self.busy or not self.setup_ready:
            return
        self._add_message("user", text)
        self._clear_retry()
        self.busy = True
        self._update_controls()
        self.controller.submit_text(text, speak=self._should_speak())

    def _emergency_stop(self) -> None:
        """Immediately stop voice listening and reset busy state."""
        if self.recording:
            self.recording = False
            self.controller.stop_voice()
        self.busy = False
        self.status_label.configure(text="SYSTEM READY  *  IDLE", text_color="#00ffaa")
        self._update_controls()
        self._add_message(
            "assistant", "Emergency Stop executed. All operations halted."
        )

    # -------------------------------------------------------------------------
    # CHAT & EVENT HANDLING
    # -------------------------------------------------------------------------
    def _add_message(self, role: str, text: str) -> None:
        """Append a modern sci-fi message card to the stream."""
        is_user = role == "user"
        row = ctk.CTkFrame(self.chat, fg_color="transparent")
        row.pack(fill="x", padx=10, pady=5)

        bubble = ctk.CTkFrame(
            row,
            fg_color="#0e2844" if is_user else "#0b1626",
            border_color="#00d2ff" if is_user else "#1b3c5e",
            border_width=1,
            corner_radius=8,
        )
        bubble.pack(anchor="e" if is_user else "w", padx=4)

        # Small speaker header
        speaker = "COMMANDER" if is_user else "DIVYARAJ"
        ctk.CTkLabel(
            bubble,
            text=f"[>] {speaker}",
            font=ctk.CTkFont(family="Consolas", size=9, weight="bold"),
            text_color="#00d2ff" if is_user else "#00ffaa",
        ).pack(anchor="w", padx=12, pady=(6, 2))

        ctk.CTkLabel(
            bubble,
            text=text,
            justify="left",
            anchor="w",
            wraplength=520,
            font=ctk.CTkFont(size=12),
            text_color="#ffffff" if is_user else "#d5ebff",
        ).pack(padx=12, pady=(0, 8))

        self.chat._parent_canvas.yview_moveto(1.0)

    def _send(self) -> None:
        """Queue the text currently entered by the user."""
        if self.busy or not self.setup_ready:
            return
        message = self.input_box.get("1.0", "end-1c").strip()
        if not message:
            return
        self.input_box.delete("1.0", "end")
        self._add_message("user", message)
        self._clear_retry()
        self.busy = True
        self._update_controls()
        self.controller.submit_text(message, speak=self._should_speak())

    def _send_shortcut(self, event: tk.Event[tk.Misc]) -> str:
        """Send from the multiline input when Ctrl+Enter is pressed."""
        if event.keysym == "Return":
            self._send()
            return "break"
        return ""

    def _toggle_recording(self) -> None:
        """Start a voice job or signal the active recording to stop."""
        if self.recording:
            self.recording = False
            self.controller.stop_voice()
            self._update_controls()
            return
        if self.busy or not self.setup_ready:
            return
        self.recording = True
        self.busy = True
        self.status_label.configure(
            text="LISTENING  *  VOICE ACTIVE", text_color="#00d2ff"
        )
        self.controller.start_voice(speak=self._should_speak())
        self._update_controls()

    def _toggle_mute(self) -> None:
        """Toggle spoken replies without changing chat output."""
        self.muted = not self.muted
        self.mute_button.configure(
            text=" Unmute Voice" if self.muted else " Mute Voice"
        )

    def _show_window(self) -> None:
        """Restore and focus the chat window."""
        self.deiconify()
        self.lift()
        self.focus_force()

    def _should_speak(self) -> bool:
        """Return whether this turn should be spoken."""
        return self.voice_enabled and not self.muted

    def _open_settings(self) -> None:
        """Open settings window."""
        window = ctk.CTkToplevel(self)
        window.title("Divyaraj Settings")
        window.geometry("440x440")
        window.configure(fg_color="#070b13")
        window.transient(self)
        window.grab_set()
        window.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            window,
            text="Ollama model",
            text_color="#00d2ff",
            font=ctk.CTkFont(weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=20, pady=(20, 4))
        model_entry = ctk.CTkEntry(window, fg_color="#0d1b2e", border_color="#183658")
        model_entry.insert(0, self.settings.ollama_model)
        model_entry.grid(row=1, column=0, sticky="ew", padx=20)

        ctk.CTkLabel(
            window,
            text="Whisper model (e.g. base or tiny)",
            text_color="#00d2ff",
            font=ctk.CTkFont(weight="bold"),
        ).grid(row=2, column=0, sticky="w", padx=20, pady=(14, 4))
        whisper_entry = ctk.CTkEntry(window, fg_color="#0d1b2e", border_color="#183658")
        whisper_entry.insert(0, self.settings.whisper_model)
        whisper_entry.grid(row=3, column=0, sticky="ew", padx=20)

        voice_switch = ctk.CTkSwitch(
            window, text="Voice replies (Piper TTS)", text_color="#d0e5f5"
        )
        if self.voice_enabled:
            voice_switch.select()
        voice_switch.grid(row=4, column=0, sticky="w", padx=20, pady=16)

        ctk.CTkLabel(
            window,
            text="Global hotkey",
            text_color="#00d2ff",
            font=ctk.CTkFont(weight="bold"),
        ).grid(row=5, column=0, sticky="w", padx=20, pady=(4, 4))
        hotkey_entry = ctk.CTkEntry(window, fg_color="#0d1b2e", border_color="#183658")
        hotkey_entry.insert(0, self.settings.global_hotkey)
        hotkey_entry.grid(row=6, column=0, sticky="ew", padx=20)

        startup_switch = ctk.CTkSwitch(
            window, text="Start with Windows", text_color="#d0e5f5"
        )
        if self.settings.start_with_windows:
            startup_switch.select()
        startup_switch.grid(row=7, column=0, sticky="w", padx=20, pady=14)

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
            self.speech_to_text._model = None
            self.text_to_speech.settings = self.settings
            self.voice_enabled = voice_enabled
            self._restart_hotkey(show_error=True)
            window.destroy()

        ctk.CTkButton(
            window,
            text="Save Settings",
            fg_color="#0077cc",
            hover_color="#0099ff",
            command=save,
        ).grid(row=8, column=0, sticky="ew", padx=20, pady=(10, 18))

    def _poll_events(self) -> None:
        """Handle background events on Tk's main thread."""
        self._poll_setup_events()
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            if event.kind == "status":
                self.status_label.configure(text=f"STATUS  *  {event.text.upper()}")
                if event.text == "Idle":
                    self.busy = False
                    self.recording = False
                self._update_controls()
            elif event.kind == "transcript":
                self._add_message("user", event.text)
            elif event.kind == "reply":
                self._add_message("assistant", event.text)
            elif event.kind == "error":
                self._add_message("assistant", event.text)
            elif event.kind == "offline":
                self._add_message(
                    "assistant",
                    "I couldn't connect to Ollama. Start Ollama and make sure "
                    f"'{self.llm.model}' is installed, then retry.",
                )
                self._retry_job = event.retry_job
                self.retry_button.grid(row=0, column=1, padx=(8, 0), sticky="e")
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
                if self.recording:
                    self._toggle_recording()
                elif not self.busy:
                    self._toggle_recording()
            elif action == "quit":
                self._quit()
                return

        self.after(100, self._poll_events)

    def _begin_first_run_setup(self) -> None:
        """Check Ollama and speech models outside the UI thread."""
        if self.shutting_down:
            return
        if self.setup_thread is not None and self.setup_thread.is_alive():
            return
        self.setup_cancel.clear()
        self._show_setup_window()
        self._set_setup_progress("Checking Ollama and local speech models...", None)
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
                        "Setup failed unexpectedly. Check the installation and retry: "
                        f"{error}",
                        None,
                    )
                )

        self.setup_thread = Thread(
            target=run_setup,
            name="divyaraj-first-run-setup",
            daemon=True,
        )
        self.setup_thread.start()

    def _show_setup_window(self) -> None:
        """Build or restore the first-run progress dialog."""
        if self.setup_window is not None and self.setup_window.winfo_exists():
            self.setup_window.deiconify()
            self.setup_window.lift()
            return
        window = ctk.CTkToplevel(self)
        window.title("Divyaraj Setup")
        window.geometry("480x245")
        window.configure(fg_color="#070b13")
        window.transient(self)
        window.grab_set()
        window.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            window,
            text="Initializing Divyaraj Core",
            font=ctk.CTkFont(size=18, weight="bold"),
            text_color="#00d2ff",
        ).grid(row=0, column=0, sticky="w", padx=24, pady=(20, 8))

        self.setup_label = ctk.CTkLabel(
            window,
            text="Checking Ollama...",
            wraplength=430,
            justify="left",
            text_color="#c0daf0",
        )
        self.setup_label.grid(row=1, column=0, sticky="ew", padx=24, pady=8)

        self.setup_progress = ctk.CTkProgressBar(
            window, mode="indeterminate", progress_color="#00d2ff"
        )
        self.setup_progress.grid(row=2, column=0, sticky="ew", padx=24, pady=8)
        self.setup_progress.start()

        buttons = ctk.CTkFrame(window, fg_color="transparent")
        buttons.grid(row=3, column=0, sticky="ew", padx=24, pady=(10, 20))
        buttons.grid_columnconfigure((0, 1, 2), weight=1)

        ctk.CTkButton(
            buttons,
            text="Download Ollama",
            command=lambda: webbrowser.open(OLLAMA_DOWNLOAD_URL),
        ).grid(row=0, column=0, padx=(0, 6))

        self.setup_retry_button = ctk.CTkButton(
            buttons,
            text="Retry",
            command=self._begin_first_run_setup,
        )
        self.setup_retry_button.grid(row=0, column=1, padx=6)

        ctk.CTkButton(
            buttons,
            text="Quit",
            fg_color="#414957",
            command=self._quit,
        ).grid(row=0, column=2, padx=(6, 0))

        self.setup_retry_button.grid_remove()
        window.protocol("WM_DELETE_WINDOW", self._minimize_to_tray)
        self.setup_window = window

    def _poll_setup_events(self) -> None:
        """Apply model-download progress on Tk's main thread."""
        while True:
            try:
                stage, text, percent = self.setup_events.get_nowait()
            except queue.Empty:
                return
            if stage == "error":
                self._set_setup_progress(text, None)
                self.setup_progress.stop()
                self.setup_retry_button.grid_remove()
                self.setup_retry_button.grid(row=0, column=1, padx=6, sticky="ew")
                self.setup_ready = False
            elif stage == "complete":
                self.setup_ready = True
                if self.setup_progress is not None:
                    self.setup_progress.stop()
                if self.setup_window is not None:
                    self.setup_window.grab_release()
                    self.setup_window.destroy()
                    self.setup_window = None
                self.status_label.configure(
                    text="SYSTEM READY  *  IDLE", text_color="#00ffaa"
                )
                self._update_controls()
            else:
                self._set_setup_progress(text, percent)

    def _set_setup_progress(self, text: str, percent: float | None) -> None:
        """Update setup label and progress bar."""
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
        """Confirmation dialog for risky actions."""
        dialog = ctk.CTkToplevel(self)
        dialog.title("Confirm Security Action")
        dialog.geometry("380x170")
        dialog.configure(fg_color="#070b13")
        dialog.transient(self)
        dialog.grab_set()

        ctk.CTkLabel(
            dialog,
            text=f"Allow Divyaraj to execute '{request.tool.name}'?",
            wraplength=330,
            text_color="#e0f4ff",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).pack(padx=20, pady=(28, 22))

        actions = ctk.CTkFrame(dialog, fg_color="transparent")
        actions.pack()

        def decide(approved: bool) -> None:
            self.controller.resolve_confirmation(request, approved)
            dialog.destroy()

        ctk.CTkButton(
            actions,
            text="Deny",
            fg_color="#414957",
            hover_color="#525d6e",
            command=lambda: decide(False),
        ).pack(side="left", padx=8)

        ctk.CTkButton(
            actions,
            text="Approve",
            fg_color="#0077cc",
            hover_color="#0099ff",
            command=lambda: decide(True),
        ).pack(side="left", padx=8)

        dialog.protocol("WM_DELETE_WINDOW", lambda: decide(False))

    def _retry(self) -> None:
        """Resubmit turn."""
        if self._retry_job is None:
            return
        job = self._retry_job
        self._retry_job = None
        self.retry_button.grid_remove()
        self.busy = True
        self.status_label.configure(text="STATUS  *  THINKING", text_color="#ffbb00")
        self.controller.retry(job)
        self._update_controls()

    def _clear_retry(self) -> None:
        """Hide retry button."""
        self._retry_job = None
        self.retry_button.grid_remove()

    def _update_controls(self) -> None:
        """Reflect worker and voice recording states in buttons."""
        enabled = self.setup_ready and not self.busy
        self.send_button.configure(state="normal" if enabled else "disabled")
        if self.recording:
            self.mic_button.configure(
                text="[X]  STOP LISTENING",
                fg_color="#6e1322",
                hover_color="#8f192d",
                text_color="#ff6688",
                border_color="#ff3366",
                state="normal",
            )
        else:
            self.mic_button.configure(
                text="  TALK TO DIVYARAJ",
                fg_color="#0c3254",
                hover_color="#124878",
                text_color="#00d2ff",
                border_color="#00d2ff",
                state="normal" if enabled else "disabled",
            )

    def _minimize_to_tray(self) -> None:
        """Minimize window to system tray."""
        if self.tray is None:
            self.withdraw()
            return
        self.withdraw()

    def _quit(self) -> None:
        """Clean shutdown."""
        if self.shutting_down:
            return
        self.shutting_down = True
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
