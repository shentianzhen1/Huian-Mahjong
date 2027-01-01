"""Windows internal Hint Alpha V0.1 shell.

This first slice wires capture, automatic per-hand recording, PublicState
diagnostics, evidence markers and safety provenance. Tile->GameState->CurrentAgent
live advice is connected in a later slice and is deliberately shown as pending
rather than guessed.
"""
import argparse
from collections import deque
from dataclasses import asdict, replace
import hashlib
import math
import os
import subprocess
from pathlib import Path
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from huian._legacy import env
from .replay_advice import (
    ReplaySegments, advice_segments, current_advice, advice_lines, hand_status,
    recommendation_parts, replay_preview,
)
from huian.rules import DEFAULT_RULE_SNAPSHOT
from huian.version import PROJECT_VERSION
from workspace.ai import CURRENT_AGENT_NAME, CURRENT_AGENT_VERSION
from workspace.vision.capture_validator.auto_recorder import (
    AutoHandRecorder,
    TemplatePhaseDetector,
)
from workspace.vision.capture_validator.backend import (
    CaptureSession,
    dpi_awareness,
    geometry,
    windows,
)
from workspace.vision.capture_validator.media import FrameHealth
from workspace.vision.tiles_v0_1.live_ocr import live_public_reader
from workspace.vision.tiles_v0_1.public_state_scores import OCRExecutableMissing

from .runtime_pipeline import (
    confirmed_public_hand_boundary,
    evaluate_runtime_report,
    interrupt_runtime_observations,
    public_hand_boundary_pending,
)
from .evidence import EvidenceSession
from .live_guard import LiveAdviceGuard
from .manual_input import evaluate_manual_input, observed_score_entry
from .user_guidance import (
    blocked_guidance,
    capture_to_hint_text,
    format_advice_blockers,
    format_replay_window_blocker,
    format_replay_context,
    format_geometry_region_changes,
    runtime_timing_text,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]
OUTPUT = PROJECT_ROOT / "data" / "hint_alpha"
# Live PublicState OCR averaged about 2.2 s per window in the local replay.
# Use a separate budget from Runtime Vision's advisory freshness limit.
PUBLIC_STATE_MAX_CAPTURE_AGE_SECONDS = 5.0


def program_location(root, build):
    """Distinguish copies even when both have the same build and folder name."""
    if not build.get("build"):
        return PROJECT_ROOT, "构建未知"
    folder = root.resolve()
    if folder.name.lower() == "current" and build.get("installation_layout") == "shared-data-current-v1":
        folder = folder.parent
    key = hashlib.sha256(os.fsencode(os.path.normcase(str(folder)))).hexdigest()[:8]
    return folder, f"{folder.name[:20]} · 目录 {key}"


class HintAlphaApp(tk.Tk):
    def __init__(self, demo=False, experimental_runtime_advisory=False):
        super().__init__()
        from .video_test import installed_build_info, ocr_source

        build = installed_build_info()
        build_id = build.get("build")
        commit = build.get("commit") or ""
        from .updater import ROOT
        from .update_ui import release_label
        self.program_folder, location = program_location(ROOT, build)
        version_label = f"{release_label(ROOT, build)} · V{PROJECT_VERSION}"
        title = f"惠安麻将 · {version_label} · 只读内测"
        if build_id:
            version_label += f" · {build_id} · {commit[:8]}"
        if experimental_runtime_advisory:
            title += " [UNPROMOTED Runtime]"
        self.title(title)
        self.demo = demo
        self.experimental_runtime_advisory = bool(experimental_runtime_advisory)

        self.session = None
        self.target = None
        self.entries = []
        self.frame = None
        self.photo = None
        self.source = {}
        self.backend_name = ""
        self.health = FrameHealth()
        self.last_received = 0.0
        self.last_rect = None
        self.black = False
        self.frames = 0

        self.evidence = None
        self.auto_recorder = None
        self.public_reader = live_public_reader()
        self.public_previous = None
        self.public_view = None
        self.public_frames = deque(maxlen=3)
        self.public_busy = False
        self.public_worker_thread = None
        self.public_disabled = False
        self.public_result_queue = queue.Queue(maxsize=1)
        self.last_public_started = 0.0

        self.live_guard = LiveAdviceGuard()
        self.runtime_frames = deque(maxlen=3)
        self.runtime_motion_retry_after = None
        self.runtime_motion_retry_active = False
        self.runtime_busy = False
        self.runtime_worker_thread = None
        self.runtime_result_queue = queue.Queue(maxsize=1)
        self.last_runtime_started = 0.0
        self.last_runtime_event_key = None
        self.manual_active = False
        self.manual_tiles = []
        self.manual_revision = 0
        self.manual_gold_status = tk.StringVar(value="本局金牌：自动识别")
        self.single_source_hand_trial = tk.BooleanVar(value=False)
        self.experimental_hand_packet = None
        try:
            from .bundled_references import resolve_bundled_references
            self.experimental_hand_packet, reference_version, reference_count = resolve_bundled_references(PROJECT_ROOT)
            reference_message = f'内置素材 {reference_version} · {reference_count}张 · 校验通过'
        except (OSError, ValueError, KeyError) as exc:
            reference_message = f'内置素材不可用：{exc}；请修复安装或手动加载'
        self.reference_pack_status = tk.StringVar(value=reference_message)
        self.blocked_detail = tk.StringVar(value="等待采集画面。")
        self.hint_latency = tk.StringVar(value="本次提示耗时：暂无")
        self.shanten_line = tk.StringVar(value="向听　—")
        self.primary_hint = tk.StringVar(value="")
        self.simple_hint = tk.StringVar(value="等待画面")
        self.experimental_edge_seams = False

        # Presentation-only live view state.  These fields summarize facts that
        # existing PublicState / Runtime Vision have already accepted; they do
        # not infer new game actions or weaken any UNKNOWN gate.
        self.timeline_events = []
        self.timeline_seen = set()
        self.last_hand_signature = None
        self.timeline_hand = None
        self.timeline_gold = None
        self.timeline_scores = None
        self.ui_hand_number = None
        self.ui_remaining_tiles = None
        self.ui_score_pair = None
        self.ui_gold_tile = None
        self.ui_hand_ok = False
        self.ui_gold_ok = False
        self.ui_hand_number_ok = False
        self.match_header_status = tk.StringVar(
            value="第 ? / 8 局  ｜  我方：UNKNOWN  ｜  金：UNKNOWN  ｜  剩余 ? 张"
        )
        self.score_header_status = tk.StringVar(value="我方 ?  ｜  对方 ?")
        self.table_hand_status = tk.StringVar(value="我的手牌：UNKNOWN")
        self.table_meld_status = tk.StringVar(value="我的副露：UNKNOWN")
        self.opponent_meld_status = tk.StringVar(value="对方副露：实时牌面尚未接入")
        self.turn_status = tk.StringVar(value="当前状态：等待可信状态")
        self.health_status = tk.StringVar(
            value="采集 —  ｜  手牌 —  ｜  金牌 —  ｜  局号 —  ｜  流水 PARTIAL"
        )

        self.backend = tk.StringVar(value="WGC")
        self.auto_record = tk.BooleanVar(value=True)
        self.capture_status = tk.StringVar(value="等待选择开心麻将窗口")
        self.vision_status = tk.StringVar(value="PublicState：等待画面")
        self.runtime_status = tk.StringVar(value="Runtime Vision：等待稳定3帧")
        self.hint_status = tk.StringVar(
            value="向听提示：等待可信手牌/金牌；Executor OFF"
        )
        self.evidence_status = tk.StringVar(value=f"证据目录：{OUTPUT}")
        self.version_status = tk.StringVar(
            value=(
                f"{version_label} | {location} | 程序目录 {self.program_folder} | OCR：{ocr_source()} | "
                f"Agent {CURRENT_AGENT_NAME} {CURRENT_AGENT_VERSION} | "
                f"Rules {DEFAULT_RULE_SNAPSHOT.label} | "
                f"{DEFAULT_RULE_SNAPSHOT.fingerprint[:12]}"
            )
        )

        self.video_test_path = tk.StringVar(value="")
        self.video_test_start = tk.StringVar(value="0")
        self.video_test_duration = tk.StringVar(value="0")
        self.video_test_interval = tk.StringVar(value="AUTO")
        self.video_test_dense_sampling = tk.BooleanVar(value=False)
        self.video_test_reference_trial = tk.BooleanVar(value=self.experimental_hand_packet is not None)
        self.replay_gold_hand = tk.StringVar(value="1")
        self.replay_gold_tile = tk.StringVar(value="自动")
        self.replay_gold_choices = {self._display_tile(t): t for t in env.BASE_TILES}
        self.video_test_reference_packet = self.experimental_hand_packet
        self.video_test_reference_status = tk.StringVar(value=reference_message)
        self.video_test_source_status = tk.StringVar(value="尚未选择录像")
        self.video_test_runtime_status = tk.StringVar(value="Runtime Vision：等待测试")
        self.video_test_public_status = tk.StringVar(value="PublicState OCR：等待测试")
        self.video_test_summary_path = None
        self.video_test_report_status = tk.StringVar(value="报告：尚未生成")
        self.video_test_progress = tk.DoubleVar(value=0.0)
        self.video_test_queue = queue.Queue(maxsize=3)
        self.video_timeline_queue = queue.Queue()
        self.video_timeline_live_started = False
        self.video_test_stop = threading.Event()
        self.video_test_thread = None
        self.video_test_running = False
        self.video_test_photo = None
        self.video_timeline_heartbeat = tk.StringVar(value="录像复盘：等待开始")
        self._build()
        from .update_ui import UpdatePanel
        self.updates = UpdatePanel(self, self.selector.master, build)
        if demo:
            self.backend_name = "SYNTHETIC"
            self.capture_status.set("合成内测画面；不会连接真实游戏")
        else:
            self.refresh()
        self.after(100, self.tick)

    def _configure_ui_style(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        self.configure(background="#edf2f8")
        style.configure("TFrame", background="#ffffff")
        style.configure("TLabel", background="#ffffff", foreground="#24354b")
        style.configure("TCheckbutton", background="#ffffff", foreground="#24354b")
        style.map("TCheckbutton", background=[("active", "#eef4fc")])
        style.configure("TNotebook", background="#edf2f8", bordercolor="#d6e0ed")
        style.configure("TNotebook.Tab", background="#e3ebf6", foreground="#38516f", padding=(16, 7))
        style.map("TNotebook.Tab",
                  background=[("selected", "#ffffff"), ("active", "#f0f5fc")],
                  foreground=[("selected", "#164a8a")])
        style.configure("TLabelframe", background="#ffffff", bordercolor="#d6e0ed")
        style.configure("TLabelframe.Label", background="#ffffff", foreground="#24354b")
        style.configure("DiagnosticHeading.TLabel", foreground="#164a8a", font=("", 10, "bold"))
        style.configure("TButton", width=-4, padding=(9, 5), background="#f4f7fb", foreground="#24354b",
                        bordercolor="#cbd8e8")
        style.map("TButton", background=[("active", "#e7effa")],
                  foreground=[("disabled", "#66788e")])
        style.configure("Primary.TButton", background="#245eac", lightcolor="#245eac",
                        darkcolor="#245eac", bordercolor="#245eac", foreground="#ffffff")
        style.map("Primary.TButton",
                  background=[("disabled", "#d9e2ef"), ("pressed", "#174680"), ("active", "#1d5198")],
                  foreground=[("disabled", "#566b85")])
        style.configure("Horizontal.TProgressbar", background="#2e70c8", troughcolor="#e5edf8",
                        bordercolor="#d6e0ed")

        style.configure("Hint.TFrame", background="#102b46")
        style.configure("Hint.TLabel", background="#102b46", foreground="#f4f9ff",
                        font=("Microsoft YaHei UI", 13, "bold"))
        style.configure("PrimaryHint.TLabel", background="#102b46", foreground="#62e2cb",
                        font=("Microsoft YaHei UI", 21, "bold"))
        style.configure("HintTitle.TLabel", background="#102b46", foreground="#62e2cb",
                        font=("Microsoft YaHei UI", 10, "bold"))
        style.configure("HintMeta.TLabel", background="#102b46", foreground="#bfd3e7")
        style.configure("Muted.TLabel", foreground="#506883")
        style.configure("Section.TLabel", foreground="#123658",
                        font=("Microsoft YaHei UI", 11, "bold"))

    def _advice_banner(self, parent):
        panel = ttk.Frame(parent, style="Hint.TFrame", padding=(16, 10))
        panel.pack(fill="x", pady=(0, 10))
        primary = self._wrapped_status(panel, self.primary_hint)
        primary.configure(style="PrimaryHint.TLabel")
        primary.pack(fill="x")
        label = self._wrapped_status(panel, self.simple_hint)
        label.configure(style="HintMeta.TLabel")
        label.pack(fill="x", pady=(2, 4))
        line = ttk.Frame(panel, style="Hint.TFrame")
        line.pack(fill="x")
        ttk.Label(line, textvariable=self.shanten_line, style="Hint.TLabel").pack(side="left")
        ttk.Label(line, textvariable=self.hint_latency, style="HintMeta.TLabel").pack(side="right")
        return label

    def _build(self):
        self._configure_ui_style()
        width = min(1320, max(960, self.winfo_screenwidth() - 48))
        height = min(820, max(620, self.winfo_screenheight() - 100))
        self.geometry(f"{width}x{height}")
        self.minsize(960, 600)

        top = ttk.Frame(self, padding=(10, 8))
        top.pack(fill="x")
        ttk.Label(top, text="投屏窗口", style="DiagnosticHeading.TLabel").grid(row=0, column=0)
        self.selector = ttk.Combobox(top, state="readonly", width=14)
        self.selector.grid(row=0, column=1, sticky="ew", padx=6)
        top.columnconfigure(1, weight=1)
        ttk.Button(top, text="刷新", command=self.refresh).grid(row=0, column=2)
        ttk.Combobox(
            top,
            state="readonly",
            textvariable=self.backend,
            values=["WGC", "PrintWindow", "屏幕区域"],
            width=11,
        ).grid(row=0, column=3, padx=6)
        ttk.Checkbutton(
            top, text="自动按局录制", variable=self.auto_record
        ).grid(row=0, column=4, padx=6)
        ttk.Button(top, text="开始内测", command=self.start, style="Primary.TButton").grid(row=0, column=5, padx=4)
        ttk.Button(top, text="停止", command=self.stop).grid(row=0, column=6, padx=2)
        ttk.Button(top, text="人工录牌", command=self.open_manual_hand).grid(
            row=0, column=7, padx=4
        )
        ttk.Button(top, text="录像复盘", command=self.open_video_test).grid(
            row=0, column=8, padx=4
        )
        gold_controls = ttk.Frame(top)
        gold_controls.grid(row=1, column=0, columnspan=9, sticky="w", pady=(6, 0))
        ttk.Label(gold_controls, textvariable=self.manual_gold_status).pack(side="left")
        ttk.Button(gold_controls, text="手动选金牌", command=self.open_manual_gold).pack(side="left", padx=8)
        ttk.Button(gold_controls, text="下一局 / 清除金牌", command=self.clear_manual_gold).pack(side="left")
        ttk.Checkbutton(gold_controls, text="试用识别（来源未验证）",
                        variable=self.single_source_hand_trial, command=self._toggle_hand_source_trial).pack(side="left", padx=8)
        ttk.Button(gold_controls, text="加载参考样本", command=self.open_hand_reference_packet).pack(side="left")

        # Keep Stop accessible even when a replay is open.
        self.live_options = gold_controls

        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=10, pady=(0, 8))

        realtime = ttk.Frame(self.notebook, padding=10)
        advice = ttk.Frame(self.notebook, padding=10)
        diagnostic = ttk.Frame(self.notebook, padding=8)
        video_test = ttk.Frame(self.notebook, padding=10)
        self.realtime_tab = realtime
        self.advice_tab = advice
        self.diagnostic_tab = diagnostic
        self.video_test_tab = video_test
        self.notebook.add(realtime, text="实时流水")
        self.notebook.add(advice, text="AI 提示")
        self.notebook.add(diagnostic, text="识别诊断")
        self.notebook.add(video_test, text="录像复盘")

        def sync_options(_event):
            if self.notebook.select() == str(video_test):
                gold_controls.grid_remove()
            else:
                gold_controls.grid()
        self.notebook.bind("<<NotebookTabChanged>>", sync_options, add="+")

        # The banner shares the same filtered text as the auxiliary window.
        self.live_advice_label = self._advice_banner(realtime)
        header = ttk.Frame(realtime)
        header.pack(fill="x", pady=(0, 8))
        ttk.Label(
            header, textvariable=self.match_header_status, style="Section.TLabel"
        ).pack(side="left", anchor="w")
        ttk.Label(
            header, textvariable=self.score_header_status, style="Section.TLabel"
        ).pack(side="right", anchor="e")

        health = ttk.Frame(realtime)
        health.pack(side="bottom", fill="x", pady=(6, 0))
        ttk.Separator(health).pack(fill="x", pady=(0, 4))
        ttk.Label(health, textvariable=self.health_status, style="Muted.TLabel").pack(side="left")
        ttk.Button(health, text="浮窗提示", command=self.open_assistant).pack(side="right")
        self.pass_review_button = ttk.Button(
            health, text="已过，查看弃牌", command=self._review_after_pass, state="disabled")
        self.pass_review_button.pack(side="right", padx=6)
        self._clear_pass_review()
        self.hint_status.trace_add("write", self._reset_nonlive_review)
        live_body = ttk.Panedwindow(realtime, orient="horizontal")
        live_body.pack(fill="both", expand=True)

        timeline_panel = ttk.Frame(live_body, padding=(0, 0, 8, 0))
        snapshot_panel = ttk.Frame(live_body, width=360)
        live_body.add(timeline_panel, weight=3)
        live_body.add(snapshot_panel, weight=2)

        ttk.Label(
            timeline_panel, text="牌局流水", style="Section.TLabel"
        ).pack(anchor="w", pady=(0, 6))
        timeline_wrap = ttk.Frame(timeline_panel)
        timeline_wrap.pack(fill="both", expand=True)
        self.timeline_text = tk.Text(
            timeline_wrap, width=36, height=5, spacing3=4,
            wrap="word",
            state="disabled",
            borderwidth=0,
            padx=10,
            pady=8,
            background="#0f172a",
            foreground="#e5e7eb",
            insertbackground="#e5e7eb",
            font=("", 11),
        )
        timeline_scroll = ttk.Scrollbar(
            timeline_wrap, orient="vertical", command=self.timeline_text.yview
        )
        self.timeline_text.configure(yscrollcommand=timeline_scroll.set)
        self.timeline_text.pack(side="left", fill="both", expand=True)
        timeline_scroll.pack(side="right", fill="y")
        self.timeline_text.tag_configure("system", foreground="#facc15")
        self.timeline_text.tag_configure("self", foreground="#60a5fa")
        self.timeline_text.tag_configure("opponent", foreground="#f87171")
        self.timeline_text.tag_configure("unknown", foreground="#9ca3af")

        ttk.Label(snapshot_panel, text="当前牌面", style="Section.TLabel").pack(anchor="w", pady=(0, 5))
        for variable in (self.table_hand_status, self.table_meld_status,
                         self.opponent_meld_status, self.turn_status):
            label = self._wrapped_status(snapshot_panel, variable)
            if variable is self.table_hand_status:
                label.configure(style="DiagnosticHeading.TLabel")
            label.pack(fill="x", pady=4)
        ttk.Separator(snapshot_panel).pack(fill="x", pady=6)
        self._wrapped_status(snapshot_panel, self.reference_pack_status).pack(fill="x")
        ttk.Label(snapshot_panel, text="双方河牌、对方副露尚未接入完整识别。",
                  style="Muted.TLabel", wraplength=290).pack(anchor="w", pady=4)

        self._advice_banner(advice)
        for heading, variable in (("当前手牌", self.table_hand_status),
                                  ("识别状态", self.runtime_status)):
            ttk.Label(advice, text=heading, style="Section.TLabel").pack(anchor="w", pady=(10, 4))
            self._wrapped_status(advice, variable).pack(fill="x")
        ttk.Separator(advice).pack(fill="x", pady=12)
        ttk.Label(advice, text="只读提示  ·  不会自动出牌", style="Muted.TLabel").pack(anchor="w")

        body = ttk.Panedwindow(diagnostic, orient="horizontal")
        body.pack(fill="both", expand=True)
        preview = ttk.Labelframe(body, text="采集预览", padding=6)
        sidebar = ttk.Frame(body, padding=(8, 0, 0, 0), width=360)
        body.add(preview, weight=3)
        body.add(sidebar, weight=1)

        self.canvas = tk.Canvas(preview, width=560, height=270,
                                background="#111827", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _: self.render())
        self.canvas.bind("<Map>", lambda _: self.render())
        self._wrapped_status(preview, self.capture_status).pack(fill="x", pady=(6, 0))

        self.assistant_window = None
        self.diagnostics_window = None
        for variable in (self.capture_status, self.hint_status):
            variable.trace_add("write", self._update_simple_hint)
        self._build_diagnostic_details(sidebar)
        actions = ttk.Frame(sidebar)
        actions.pack(fill="x", pady=(8, 0))
        ttk.Button(actions, text="独立诊断", command=self.open_diagnostics).pack(side="left")
        ttk.Button(actions, text="辅助窗口", command=self.open_assistant).pack(side="left", padx=6)
        self._update_simple_hint()

        self._append_timeline(
            "unknown",
            "等待实时采集；未确认的局号、金牌或动作都会保持 UNKNOWN。",
            key=("boot",),
        )

        # --- 录像复盘：直接解码原文件，不经过播放器/WGC ---
        video_controls = ttk.Frame(video_test)
        video_controls.pack(fill="x")
        ttk.Label(video_controls, text="真实对局录像").grid(row=0, column=0, sticky="w")
        video_entry = ttk.Entry(
            video_controls, textvariable=self.video_test_path, state="readonly", width=22
        )
        video_entry.grid(row=0, column=1, columnspan=5, sticky="ew", padx=6)
        ttk.Button(
            video_controls, text="选择录像", command=self.choose_video_test_file
        ).grid(row=0, column=6, padx=4)

        gold_row = ttk.Frame(video_controls)
        gold_row.grid(row=0, column=7, padx=4)
        ttk.Label(gold_row, text="第").pack(side="left")
        ttk.Combobox(gold_row, state="readonly", width=2, values=tuple(range(1, 9)),
                     textvariable=self.replay_gold_hand).pack(side="left")
        ttk.Label(gold_row, text="局金牌").pack(side="left")
        ttk.Combobox(gold_row, state="readonly", width=6,
                     values=("自动", *self.replay_gold_choices),
                     textvariable=self.replay_gold_tile).pack(side="left")

        self.video_test_auto_status = tk.StringVar(
            value="自动参数：从 0 秒开始 · 跑完整段录像 · 采样间隔自动"
        )
        ttk.Label(
            video_controls,
            textvariable=self.video_test_auto_status,
        ).grid(row=1, column=0, columnspan=7, sticky="w", pady=(8, 0))
        video_controls.columnconfigure(1, weight=1)

        range_row = ttk.Frame(video_test)
        range_row.pack(fill="x", pady=(6, 0))
        for label, variable in (
            ("起始秒数", self.video_test_start),
            ("时长（秒，0 到结尾）", self.video_test_duration),
        ):
            ttk.Label(range_row, text=label).pack(side="left")
            ttk.Entry(range_row, textvariable=variable, width=8).pack(side="left", padx=(4, 12))

        action_row = ttk.Frame(video_test)
        action_row.pack(fill="x", pady=10)
        ttk.Button(action_row, text="开始自动复盘", command=self.start_video_test, style="Primary.TButton").pack(
            side="left"
        )
        ttk.Button(action_row, text="停止复盘", command=self.stop_video_test).pack(
            side="left", padx=6
        )
        ttk.Checkbutton(
            action_row, text="密集采样（约 0.1 秒）", variable=self.video_test_dense_sampling,
        ).pack(side="left", padx=6)
        ttk.Checkbutton(
            range_row, text="复盘试用识别", variable=self.video_test_reference_trial,
        ).pack(side="left")
        ttk.Button(
            range_row, text="加载复盘素材",
            command=lambda: self.open_hand_reference_packet(replay=True),
        ).pack(side="left", padx=6)
        replay_status = self._wrapped_status(action_row, self.video_test_reference_status)
        replay_status.configure(style="Muted.TLabel")
        replay_status.pack(side="left", fill="x", expand=True, padx=8)

        self.video_test_bar = ttk.Progressbar(
            video_test, variable=self.video_test_progress, maximum=100
        )
        self.video_test_bar.pack(fill="x", pady=(0, 10))

        report_buttons = ttk.Frame(video_test)
        report_buttons.pack(side="bottom", fill="x", pady=(6, 0))
        self.video_test_open_summary = ttk.Button(
            report_buttons, text="打开 AI 报告", state="disabled",
            command=lambda: self._open_replay_output(self.video_test_summary_path),
        )
        self.video_test_open_summary.pack(side="left")
        ttk.Button(
            report_buttons, text="打开报告文件夹",
            command=lambda: self._open_replay_output(OUTPUT / "video_tests", folder=True),
        ).pack(side="left", padx=6)
        report_path = ttk.Entry(report_buttons, textvariable=self.video_test_report_status,
                                state="readonly", width=38)
        report_path.pack(side="left", fill="x", expand=True, padx=(6, 0))

        video_body = ttk.Panedwindow(video_test, orient="horizontal")
        video_body.pack(fill="both", expand=True)
        video_preview_frame = ttk.Labelframe(video_body, text="录像预览", padding=6)
        video_result_frame = ttk.Frame(video_body, width=410, padding=(8, 0, 0, 0))
        video_body.add(video_preview_frame, weight=3)
        video_body.add(video_result_frame, weight=2)

        advice_box = ttk.LabelFrame(video_preview_frame, text="出牌建议 · 理论上限未扣河牌和副露")
        advice_box.pack(side="bottom", fill="x", pady=(5, 0))
        self.replay_primary = ttk.Label(advice_box, font=("Microsoft YaHei UI", 20, "bold"),
                                        foreground="#075c56", wraplength=440)
        self.replay_primary.pack(fill="x", padx=8)
        self.replay_primary.bind("<Configure>", lambda e: e.widget.configure(wraplength=max(1, e.width-4)))
        top = ttk.Frame(advice_box)
        top.pack(side="bottom", fill="x", pady=3)
        self.replay_level = ttk.Label(top, font=("", 13, "bold"), foreground="#103e75")
        self.replay_level.pack(side="left", padx=8)
        nav = self.replay_nav = ttk.Frame(top)
        ttk.Button(nav, text="上一段", width=6, command=lambda: self._select_segment(-1)).pack(side="left")
        self.segment = ttk.Combobox(nav, state="readonly", width=26)
        self.segment.pack(side="left")
        self.segment.bind("<<ComboboxSelected>>", lambda _: self._select_segment(0))
        ttk.Button(nav, text="下一段", width=6, command=lambda: self._select_segment(1)).pack(side="left")
        self.replay_advice_text = tk.Text(
            advice_box, height=3, width=30, wrap="char", state="disabled",
            background="#eef6ff", foreground="#103e75", font=("", 11, "bold"),
            padx=8, pady=5, relief="flat", spacing3=3,
        )
        scroll = ttk.Scrollbar(advice_box, command=self.replay_advice_text.yview)
        scroll.pack(side="right", fill="y")
        self.replay_advice_text.configure(yscrollcommand=scroll.set)
        self.replay_advice_text.pack(fill="x", expand=True)
        self._show_replay_advice("开始复盘后，摸牌并确认手牌时显示弃牌候选。")
        self.video_test_canvas = tk.Canvas(
            video_preview_frame, width=380, height=210, background="#111827", highlightthickness=0
        )
        self.video_test_canvas.pack(fill="both", expand=True)

        ttk.Label(
            video_result_frame, text="录像复盘结果", font=("", 12, "bold")
        ).pack(anchor="w", pady=(0, 8))
        for variable in (
            self.video_test_source_status,
            self.video_test_runtime_status,
            self.video_test_public_status,
        ):
            self._wrapped_status(video_result_frame, variable).pack(fill="x", pady=3)
        ttk.Separator(video_result_frame).pack(fill="x", pady=10)
        ttk.Label(
            video_result_frame,
            text="自动流水草稿",
            font=("", 11, "bold"),
        ).pack(anchor="w", pady=(0, 5))
        ttk.Label(
            video_result_frame,
            textvariable=self.video_timeline_heartbeat,
            wraplength=390,
            justify="left",
        ).pack(anchor="w", fill="x", pady=(0, 5))
        timeline_wrap = ttk.Frame(video_result_frame)
        timeline_wrap.pack(fill="both", expand=True)
        self.video_timeline_text = tk.Text(
            timeline_wrap,
            height=5, width=36,
            wrap="word",
            state="disabled",
            borderwidth=0,
            padx=8,
            pady=6,
            background="#0f172a",
            foreground="#e5e7eb",
            font=("", 10),
        )
        video_timeline_scroll = ttk.Scrollbar(
            timeline_wrap, orient="vertical", command=self.video_timeline_text.yview
        )
        self.video_timeline_text.configure(yscrollcommand=video_timeline_scroll.set)
        self.video_timeline_text.pack(side="left", fill="both", expand=True)
        video_timeline_scroll.pack(side="right", fill="y")
        self._set_video_timeline_lines([
            "选择录像后自动整段复盘。",
            "当前流水先记录换局、开金、比分变化和可信手牌快照；",
            "弃牌/吃/碰/杠需要 #69 公共区域证据，缺失时保持 UNKNOWN/PARTIAL。",
        ])

    def _select_segment(self, delta):
        if not self.segment_lines:
            return
        index = (self.segment.current() + delta) % len(self.segment_lines)
        self.segment.current(index)
        self._write_advice(self.segment_lines[index])
        from io import BytesIO
        data = self.segment_images.get(index)
        if data:
            with Image.open(BytesIO(data)) as image:
                self._render_video_test_frame(image)
        else:
            self._clear_video_preview()
            self.video_test_canvas.create_text(
                12, 12, text="该段未缓存画面", fill="white", anchor="nw")

    def _clear_video_preview(self):
        self.video_test_canvas.delete("all")
        self.video_test_photo = None

    def _show_replay_advice(self, message, rows=None, history=None):
        if "replay_nav" not in self.__dict__:
            return
        self.replay_nav.pack_forget()
        self.segment_lines = []
        self.segment_images = history.previews if history is not None else {}
        if rows or history is not None:
            entries = history.entries() if history is not None else advice_segments(rows)[1]
            self.segment_lines = [entry[1] for entry in entries]
            if entries:
                self.segment.configure(values=[
                    f"历史 {i}/{len(entries)}　{entry[0]}" for i, entry in enumerate(entries, 1)
                ])
                self.replay_nav.pack(side="right")
                self.segment.current(0)
                self._select_segment(0)
                return
        self._write_advice(message)

    def _write_advice(self, message):
        level, message = advice_lines(message)
        if "replay_primary" in vars(self):
            primary, message = recommendation_parts(message) if level.startswith("打后") else ("", message)
            self.replay_primary.configure(text=primary)
        self.replay_level.configure(text=level)
        box = self.__dict__.get("replay_advice_text")
        if box is None:
            return
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("end", message)
        box.configure(state="disabled")
        box.yview_moveto(0)

    def _set_video_timeline_lines(self, lines):
        if not hasattr(self, "video_timeline_text"):
            return
        self.video_timeline_text.configure(state="normal")
        self.video_timeline_text.delete("1.0", "end")
        for line in lines:
            self.video_timeline_text.insert("end", str(line) + "\n")
        self.video_timeline_text.configure(state="disabled")
        self.video_timeline_text.see("end")

    def _append_video_timeline_lines(self, lines):
        if not hasattr(self, "video_timeline_text"):
            return
        lines = list(lines)
        if not lines:
            return
        self.video_timeline_text.configure(state="normal")
        for line in lines:
            self.video_timeline_text.insert("end", str(line) + "\n")
        self.video_timeline_text.configure(state="disabled")
        self.video_timeline_text.see("end")

    @staticmethod
    def _display_tile(tile):
        if not tile or tile == "UNKNOWN":
            return "UNKNOWN"
        return env.CN.get(tile, tile)

    @classmethod
    def _display_tiles(cls, tiles):
        values = [cls._display_tile(tile) for tile in tiles if tile]
        return " ".join(values) if values else "UNKNOWN"

    def _clear_timeline(self):
        self.timeline_events = []
        self.timeline_seen = set()
        self.last_hand_signature = None
        self.timeline_hand = None
        self.timeline_gold = None
        self.timeline_scores = None
        if hasattr(self, "timeline_text"):
            self.timeline_text.configure(state="normal")
            self.timeline_text.delete("1.0", "end")
            self.timeline_text.configure(state="disabled")

    def _append_timeline(self, kind, text, *, key=None):
        if key is not None and key in self.timeline_seen:
            return
        if key is not None:
            self.timeline_seen.add(key)
        stamp = time.strftime("%H:%M:%S")
        row = (stamp, kind, text)
        self.timeline_events.append(row)
        if len(self.timeline_events) > 300:
            self.timeline_events = self.timeline_events[-300:]
        if not hasattr(self, "timeline_text"):
            return
        self.timeline_text.configure(state="normal")
        self.timeline_text.insert("end", f"{stamp}  {text}\n", kind)
        self.timeline_text.see("end")
        self.timeline_text.configure(state="disabled")

    def _refresh_header(self):
        hand = self.ui_hand_number if self.ui_hand_number is not None else "?"
        remaining = (
            self.ui_remaining_tiles if self.ui_remaining_tiles is not None else "?"
        )
        gold = self._display_tile(self.ui_gold_tile)
        self.match_header_status.set(
            f"第 {hand} / 8 局  ｜  我方：UNKNOWN  ｜  金：{gold}  ｜  剩余 {remaining} 张"
        )
        if self.ui_score_pair is None:
            self.score_header_status.set("我方 ?  ｜  对方 ?")
        else:
            top_right, bottom_left = self.ui_score_pair
            self.score_header_status.set(
                f"我方 {bottom_left}  ｜  对方 {top_right}"
            )

    def _refresh_health(self):
        capture_ok = self.frame is not None and not self.black
        self.health_status.set(
            "采集 "
            + ("✅" if capture_ok else "—")
            + "  ｜  手牌 "
            + ("✅" if self.ui_hand_ok else "❌")
            + "  ｜  金牌 "
            + ("✅" if self.ui_gold_ok else "❌")
            + "  ｜  局号 "
            + ("✅" if self.ui_hand_number_ok else "❌")
            + "  ｜  流水 PARTIAL"
        )

    def _begin_live_view(self, label):
        self._clear_timeline()
        self.ui_hand_number = None
        self.ui_remaining_tiles = None
        self.ui_score_pair = None
        self.ui_gold_tile = None
        self.ui_hand_ok = False
        self.ui_gold_ok = False
        self.ui_hand_number_ok = False
        self.table_hand_status.set("我的手牌：UNKNOWN")
        self.table_meld_status.set("我的副露：UNKNOWN")
        self.opponent_meld_status.set("对方副露：实时牌面尚未接入")
        self.turn_status.set("当前状态：等待可信状态")
        self._refresh_header()
        self._refresh_health()
        self._append_timeline("system", label, key=("session_start", label))

    def _update_public_view(self, observation):
        self.ui_hand_number = observation.hand_number
        self.ui_remaining_tiles = observation.remaining_tiles
        self.ui_score_pair = observation.score_pair
        self.ui_hand_number_ok = observation.hand_number is not None

        if observation.hand_number is not None and observation.hand_number != self.timeline_hand:
            self.last_hand_signature = None
            self.timeline_hand = observation.hand_number
            self.timeline_gold = None
            self.ui_gold_tile = None
            self.ui_gold_ok = False
            self.ui_hand_ok = False
            self.table_hand_status.set("我的手牌：UNKNOWN")
            self.table_meld_status.set("我的副露：UNKNOWN")
            self.turn_status.set("当前状态：新一局，等待可信牌面")
            self._append_timeline(
                "system",
                f"第 {observation.hand_number} / 8 局",
                key=("hand", observation.hand_number),
            )

        if observation.score_pair is not None and observation.score_pair != self.timeline_scores:
            self.timeline_scores = observation.score_pair
            top_right, bottom_left = observation.score_pair
            self._append_timeline(
                "system",
                f"比分：我方 {bottom_left} / 对方 {top_right}",
                key=("scores", observation.score_pair),
            )

        self._refresh_header()
        self._refresh_health()

    @classmethod
    def _format_own_melds(cls, snapshot):
        if not snapshot.meld_trusted[0]:
            return "我的副露：UNKNOWN"
        groups = snapshot.melds[0]
        if not groups:
            return "我的副露：0 组"
        faces = " / ".join(
            "牌面未确认" if any(tile is None for tile in group)
            else cls._display_tiles(group)
            for group in groups
        )
        return f"我的副露：{len(groups)} 组（{faces}）"

    def _update_snapshot_view(self, snapshot, result, *, source_label):
        own_hand = tuple(snapshot.own_hand)
        trusted_hand = bool(snapshot.hand_trusted) and bool(own_hand)
        self.ui_hand_ok = trusted_hand
        self.ui_gold_ok = bool(snapshot.gold_trusted and snapshot.gold_tile)
        if trusted_hand:
            self.table_hand_status.set(
                "我的手牌：" + self._display_tiles(own_hand)
            )
        else:
            self.table_hand_status.set("我的手牌：UNKNOWN")

        self.table_meld_status.set(self._format_own_melds(snapshot))

        if self.ui_gold_ok:
            gold = snapshot.gold_tile
            self.ui_gold_tile = gold
            if gold != self.timeline_gold:
                old = self.timeline_gold
                self.timeline_gold = gold
                message = (
                    f"开金：{self._display_tile(gold)}"
                    if old is None
                    else f"金牌识别更新：{self._display_tile(gold)}"
                )
                self._append_timeline(
                    "system",
                    message,
                    key=("gold", self.timeline_hand, gold),
                )

        if not result.allowed:
            issue = ",".join(result.issues[:2]) or "snapshot_untrusted"
            self.turn_status.set(f"当前状态：UNKNOWN（{issue}）")
        elif result.phase == "ACTION_PROMPT":
            self.turn_status.set("当前状态：请先核对桌面操作按钮")
        elif result.phase == "PRE_DRAW":
            self.turn_status.set("当前状态：等待摸牌 / 结构向听可用")
        elif result.phase == "POST_DRAW":
            self.turn_status.set("当前状态：已摸牌 / 等待弃牌")
        elif result.phase == "POST_DRAW_COMPLETE":
            self.turn_status.set("当前状态：普通结构完成 / 等待规则确认")
        else:
            self.turn_status.set(f"当前状态：{result.phase or result.status}")

        if trusted_hand and source_label == "runtime":
            signature = tuple(sorted(own_hand))
            if signature != getattr(self, "last_hand_signature", None):
                self.last_hand_signature = signature
                self._append_timeline("self", f"我方手牌（{len(own_hand)}张）：" + self._display_tiles(own_hand))
        if source_label == "manual":
            self._append_timeline(
                "self",
                f"人工更新当前手牌：{len(own_hand)} 张；金={self._display_tile(snapshot.gold_tile)}",
                key=("manual_snapshot", snapshot.stream_epoch),
            )
        self._refresh_header()
        self._refresh_health()

    def open_video_test(self):
        self.notebook.select(self.video_test_tab)
        if not self.video_test_path.get():
            self.choose_video_test_file()

    def _video_reference_packet(self):
        if self.video_test_reference_trial.get():
            if self.video_test_reference_packet is None:
                raise ValueError("复盘试用识别需要先加载参考素材。")
            return self.video_test_reference_packet
        return None

    def choose_video_test_file(self):
        path = filedialog.askopenfilename(
            title="选择真实对局录像",
            filetypes=(
                ("视频文件", "*.mp4 *.mov *.avi *.mkv *.m4v"),
                ("所有文件", "*.*"),
            ),
        )
        if not path:
            return
        self.replay_gold_tile.set("自动")
        self.replay_gold_hand.set("1")
        self.video_test_path.set(path)
        self._clear_video_preview()
        self._show_replay_advice("已选择录像，等待开始复盘")
        try:
            from .video_test import (
                REPLAY_OCR_INTERVAL_SECONDS,
                automatic_sample_interval,
                probe_video,
            )

            meta = probe_video(path)
        except Exception as exc:
            self.video_test_source_status.set(f"录像无法读取：{exc}")
            return

        self.video_test_start.set("0")
        self.video_test_duration.set("0")
        status = f"录像全长 {meta['duration_seconds']:.1f}s"
        try:
            interval = automatic_sample_interval(
                meta, reference_trial=self._video_reference_packet() is not None,
                dense_sampling=self.video_test_dense_sampling.get(),
            )
        except ValueError as exc:
            self.video_test_interval.set("AUTO")
            self.video_test_auto_status.set(f"{status} · {exc}")
        else:
            self.video_test_interval.set(f"{interval:.3f}")
            self.video_test_auto_status.set(
                f"{status} · Vision采样约 {interval:.3f}s · "
                f"OCR约每 {REPLAY_OCR_INTERVAL_SECONDS:.1f}s · 可指定复盘片段"
            )
        self._set_video_source_status(meta)

    def _set_video_source_status(self, source):
        delta = float(source.get("aspect_ratio_delta_percent", 0.0))
        reference = source.get("reference_frame_size") or (2796, 1290)
        self.video_test_source_status.set(
            "原始录像："
            f"{source['width']}×{source['height']} | "
            f"{source['fps']:.2f} FPS | "
            f"{source['duration_seconds']:.1f}s | "
            f"比例={source['aspect_ratio']:.4f} | "
            f"相对对照 {reference[0]}×{reference[1]} 差 {delta:.2f}%"
        )

    def _open_replay_output(self, path, *, folder=False):
        if path is None:
            return
        path = Path(path)
        try:
            if folder:
                path.mkdir(parents=True, exist_ok=True)
                os.startfile(path)
            else:
                subprocess.Popen(["notepad.exe", str(path)])
        except (AttributeError, OSError) as exc:
            messagebox.showerror("无法打开复盘输出", str(exc))

    def start_video_test(self):
        if self.video_test_running:
            messagebox.showinfo("录像复盘", "请等当前复盘结束或停止后再开始。")
            return
        path = self.video_test_path.get().strip()
        if not path:
            self.choose_video_test_file()
            path = self.video_test_path.get().strip()
        if not path:
            return
        try:
            from .video_test import automatic_sample_interval, probe_video

            meta = probe_video(path)
            try:
                start = float(self.video_test_start.get().strip() or "0")
                duration = float(self.video_test_duration.get().strip() or "0")
            except ValueError:
                raise ValueError("起始秒数和复盘时长请填写数字。") from None
            if not all(math.isfinite(value) and value >= 0 for value in (start, duration)):
                raise ValueError("起始秒数和复盘时长必须是有限的非负数。")
            fps = meta["fps"]
            total_duration = meta["duration_seconds"]
            if start >= total_duration or round(start * fps) >= meta["frame_count"]:
                raise ValueError("起始位置已超出录像的有效画面。")
            end = min(start + duration, total_duration) if duration else total_duration
            reference_packet = self._video_reference_packet()
            interval = automatic_sample_interval(
                meta, reference_trial=reference_packet is not None,
                dense_sampling=self.video_test_dense_sampling.get(),
            )
            # Match the decoder's exclusive end frame and three-sample window.
            stride = max(1, round(interval * fps))
            if round(start * fps) + 2 * stride >= round(end * fps):
                raise ValueError("所选片段不足 3 个采样帧，请延长复盘时长或启用密集采样。")
            manual_gold = {}
            if self.replay_gold_tile.get() != "自动":
                if reference_packet is None:
                    raise ValueError("指定局号金牌需开启复盘试用识别并加载参考素材。")
                manual_gold[int(self.replay_gold_hand.get())] = self.replay_gold_choices[
                    self.replay_gold_tile.get()
                ]
            self.video_test_interval.set(f"{interval:.3f}")
            self.video_test_auto_status.set(
                f"本次复盘：{start:g}–{end:g} 秒 · 采样约 {interval:.3f}s · "
                f"{'试用识别' if reference_packet else '标准识别'}"
            )
        except Exception as exc:
            messagebox.showerror("录像测试未开始", str(exc))
            return

        self.stop()
        if self.evidence is not None:
            messagebox.showerror("录像测试未开始", "上次证据会话关闭失败，请先处理保存错误。")
            return

        self.video_test_stop = threading.Event()
        self.video_test_queue = queue.Queue(maxsize=3)
        self.video_timeline_queue = queue.Queue()
        self.video_timeline_live_started = False
        self.video_test_running = True
        self.video_test_progress.set(0)
        self.video_test_runtime_status.set("Runtime Vision：正在读取原始录像……")
        self._clear_video_preview()
        self._show_replay_advice("正在分析，等待牌面确认")
        self.video_test_public_status.set("PublicState OCR：正在读取原始录像……")
        self.video_test_summary_path = None
        self.video_test_open_summary.configure(state="disabled")
        self.video_test_report_status.set("报告：自动复盘进行中")
        self.video_timeline_heartbeat.set(f"录像复盘：{start:g}s / 正在初始化")
        self._set_video_timeline_lines([
            "流水会边处理边更新；没有可信事件时保持 UNKNOWN，不会伪造动作。"
        ])
        self.notebook.select(self.video_test_tab)

        worker = threading.Thread(
            target=self._video_test_worker,
            args=(
                path,
                start,
                duration,
                end,
                interval,
                self.video_test_stop,
                self.video_test_queue,
                self.video_timeline_queue,
                reference_packet,
                manual_gold,
            ),
            daemon=True,
        )
        self.video_test_thread = worker
        worker.start()

    def stop_video_test(self):
        if self.video_test_running:
            self.video_test_stop.set()
            self.video_test_report_status.set("报告：正在停止，已完成窗口仍会保留")

    def _video_test_worker(
        self,
        path,
        start,
        duration,
        selected_end,
        interval,
        stop_event,
        output_queue,
        timeline_queue,
        reference_packet,
        manual_gold=None,
    ):
        def emit(message):
            try:
                output_queue.put_nowait(message)
            except queue.Full:
                # The replay worker is the only producer. A full queue contains
                # older progress that can be replaced by this message.
                try:
                    output_queue.get_nowait()
                except queue.Empty:
                    pass
                output_queue.put_nowait(message)

        try:
            from .video_test import run_video_test

            selected_span = selected_end - start

            history = ReplaySegments()

            def on_window(payload):
                history.observe(payload["runtime"], payload.get("preview"))
                progress = min(
                    100.0,
                    max(0.0, (payload["source_seconds"] - start) / selected_span * 100.0),
                )
                for line in payload.get("timeline_lines") or ():
                    timeline_queue.put_nowait(line)
                emit(("progress", progress, payload))

            stamp = time.strftime("%Y%m%d_%H%M%S")
            run_id = time.time_ns()
            safe_stem = "".join(
                char if char.isalnum() or char in "-_" else "_"
                for char in Path(path).stem
            )[:60]
            report_path = (
                OUTPUT / "video_tests" / f"{stamp}_{run_id}_{safe_stem or 'video'}.json"
            )
            result = run_video_test(
                path,
                dataset_root=PROJECT_ROOT / "dataset" / "tiles_runtime_v0_2",
                start_seconds=start,
                duration_seconds=duration,
                sample_interval_seconds=interval,
                output_path=report_path,
                stop_event=stop_event,
                on_window=on_window,
                reference_packet=reference_packet,
                **({"manual_gold_by_hand": manual_gold} if manual_gold else {}),
            )
            emit(("done", result, history))
        except Exception as exc:
            emit(("error", f"{type(exc).__name__}: {exc}"))

    def _render_video_test_frame(self, image):
        if image is None:
            return
        size = (max(1, self.video_test_canvas.winfo_width()),
                max(1, self.video_test_canvas.winfo_height()))
        if min(size) < 4:
            return
        preview = replay_preview(image, size)
        self.video_test_photo = ImageTk.PhotoImage(preview)
        self.video_test_canvas.delete("all")
        self.video_test_canvas.create_image(
            self.video_test_canvas.winfo_width() / 2,
            self.video_test_canvas.winfo_height() / 2,
            image=self.video_test_photo,
            anchor="center",
        )

    def _consume_video_test_events(self):
        live_lines = []
        for _ in range(50):
            try:
                live_lines.append(self.video_timeline_queue.get_nowait())
            except queue.Empty:
                break
        if live_lines:
            if not self.video_timeline_live_started:
                self._set_video_timeline_lines([])
                self.video_timeline_live_started = True
            self._append_video_timeline_lines(live_lines)

        for _ in range(3):
            try:
                item = self.video_test_queue.get_nowait()
            except queue.Empty:
                return
            kind = item[0]
            if kind == "progress":
                _, progress, payload = item
                self.video_test_progress.set(progress)
                self._render_video_test_frame(payload.get("preview"))
                processed = float(payload.get("source_seconds") or 0.0)
                event_count = int(payload.get("timeline_event_count") or 0)
                self.video_timeline_heartbeat.set(
                    f"录像复盘：已处理 {processed:.1f}s | "
                    f"进度 {progress:.1f}% | "
                    f"可信流水事件 {event_count} 条"
                    + (" | 当前无新增可信事件" if not payload.get("timeline_lines") else "")
                )
                runtime = payload["runtime"]
                snapshot = runtime.get("snapshot") or {}
                public = payload["public_state"]
                diagnostics = runtime["diagnostics"]
                blocker = diagnostics["primary_advice_blocker"]
                self._show_replay_advice(current_advice(
                    runtime, processed, format_replay_window_blocker(
                        blocker, runtime.get("geometry_issues") or ())))

                gold = self._display_tile(snapshot.get("gold_tile"))
                allowed = "ACCEPT" if runtime.get("display_allowed") else "BLOCK"
                self.video_test_runtime_status.set(
                    f"Runtime Vision：窗口{payload['window_index']} | "
                    f"源视频={payload['source_seconds']:.1f}s | "
                    f"{allowed} | {hand_status(snapshot, diagnostics)} | 金={gold}\n"
                    + (runtime.get("completion_message") or format_replay_window_blocker(
                        blocker, runtime.get("geometry_issues") or ()))
                )
                if public.get("error"):
                    self.video_test_public_status.set(
                        "PublicState OCR：" + public["error"]
                    )
                else:
                    obs = public.get("observation") or {}
                    mode = "复用" if public.get("reused") else "新采样"
                    self.video_test_public_status.set(
                        f"PublicState OCR（{mode}）："
                        f"第{obs.get('hand_number') or '?'}局 | "
                        f"余牌={obs.get('remaining_tiles')} | "
                        f"比分={obs.get('score_pair')} | "
                        f"issues={','.join(obs.get('issues') or ()) or 'none'}"
                    )
            elif kind == "done":
                result = item[1]
                self.video_test_running = False
                decode_error = result.get("decode_error")
                status = "完成"
                if decode_error:
                    status = "解码中断，已保留部分结果"
                elif result.get("stopped_early"):
                    status = "已提前停止"
                else:
                    self.video_test_progress.set(100)
                coverage = result.get("replay_coverage") or {}
                last_seconds = coverage.get("last_processed_seconds")
                processed = f" | 已分析至 {last_seconds:.2f} 秒" if last_seconds is not None else ""
                self.video_timeline_heartbeat.set(
                    f"录像复盘：{status}{processed} | 流水事件 "
                    f"{len((result.get('timeline') or {}).get('events') or ())} 条"
                )
                source = result["source"]
                self._set_video_source_status(source)
                used_reference = source.get("reference_packet")
                if used_reference:
                    label = f"{used_reference['version']} · {used_reference['count']} 张"
                    status = self.video_test_auto_status.get()
                    self.video_test_auto_status.set(f"{status} · 素材 {label}")
                self._show_replay_advice("本次未生成弃牌候选，请查看右侧识别结果。", rows=result.get("rows"),
                                         history=item[2] if len(item) > 2 else None)
                runtime = result["runtime"]
                gold_votes = runtime.get("gold_tile_votes") or {}
                missing_gold = runtime.get("missing_concealed_gold_candidate_windows") or {}
                missing_gold_summary = "、".join(
                    f"{tile} {count}窗" for tile, count in missing_gold.items()
                )
                deltas = runtime.get("completion_hand_deltas") or []
                review = ""
                if deltas:
                    item = deltas[-1]
                    tile = self._tile_label(item['missing_tile'])
                    options = "、".join(self._tile_label(t) for t in item['structural_candidates'])
                    review = (f"\n完成牌型后手牌变化 {len(deltas)} 次，末次 {item['after_seconds']:.1f} 秒"
                              f"少了{tile}（动作未确认） · 牌型候选 {options}")
                layout_checks = runtime.get("layout_draw_windows", 0)
                checks = runtime.get("draw_recheck_windows", 0) + layout_checks
                if checks:
                    advised = (runtime.get("draw_recheck_discard_windows", 0)
                               + runtime.get("layout_draw_discard_windows", 0))
                    review += (f"\n摸牌补采 {checks} 窗（定位补采 {layout_checks} 窗）"
                               f" · 其中 {advised} 窗有弃牌建议")
                gaps = runtime.get("draw_gap_reviews") or []
                if gaps:
                    gap = gaps[-1]
                    review += (f"\n事后复盘 · 摸牌未识别 {len(gaps)} 段，末次 "
                               f"{gap['before_seconds']:.1f}–{gap['after_seconds']:.1f} 秒："
                               f"少了{self._tile_label(gap['missing_tile'])}，"
                               f"多了{self._tile_label(gap['added_tile'])}（动作未确认）")
                self.video_test_runtime_status.set(
                    "Runtime Vision："
                    f"{runtime['accepted_windows']}接受 / "
                    f"{runtime['blocked_windows']}阻塞 | "
                    f"结构完成{runtime.get('structure_complete_windows', 0)}窗"
                    f"（疑似操作按钮{runtime.get('complete_with_possible_action_pair', 0)}窗） | "
                    f"手牌可信{runtime['trusted_hand_windows']}窗 | "
                    f"金牌可信{runtime['trusted_gold_windows']}窗 | "
                    f"金牌票数={gold_votes or 'none'}\n"
                    + format_advice_blockers(runtime.get('structural_blocker_windows'))
                    + format_geometry_region_changes(runtime.get('geometry_region_count_change_windows'))
                    + review
                    + format_replay_context(runtime)
                    + (f"\n待复核金标候选：{missing_gold_summary}" if missing_gold_summary else "")
                )
                public = result["public_state"]
                engine = (result.get("runtime_environment") or {}).get("ocr_source", "未知")
                self.video_test_public_status.set(
                    f"PublicState OCR（{engine}）："
                    f"全部字段有效 {public['valid_windows']}/{public['windows']} 窗 | "
                    f"余牌确认 {public.get('wall_confirmed', 0)}/{public.get('wall_samples', 0)} 次（不含复用）\n"
                    f"局号票数={public['hand_number_votes'] or 'none'} | "
                    f"OCR错误窗={public['error_windows']}"
                    + (" · 未找到 OCR，请完整解压新版后启动" if public.get("missing_ocr_windows") else "")
                )
                from .video_test import render_video_timeline

                timeline = result.get("timeline") or {}
                self._set_video_timeline_lines(render_video_timeline(timeline))
                suffix = "（已提前停止）" if result.get("stopped_early") else ""
                if decode_error:
                    suffix = f"（第 {decode_error['frame_index']} 帧解码中断）"
                self.video_test_summary_path = result.get("summary_path")
                self.video_test_open_summary.configure(
                    state="normal" if self.video_test_summary_path else "disabled"
                )
                self.video_test_report_status.set(
                    "报告："
                    f"{result.get('report_path', '未写入')} | "
                    f"流水={result.get('timeline_text_path', '未写入')} {suffix}"
                )
            elif kind == "error":
                self.video_test_running = False
                self.video_test_runtime_status.set("Runtime Vision：复盘失败")
                self._show_replay_advice("复盘失败，请查看报告信息")
                self.video_test_public_status.set("PublicState OCR：复盘失败")
                self.video_test_report_status.set(f"报告：{item[1]}")
                self.video_timeline_heartbeat.set("录像复盘：失败")
                self._set_video_timeline_lines([f"复盘失败：{item[1]}"])

    def _update_simple_hint(self, *_):
        text = self.hint_status.get()
        capture = self.capture_status.get()
        if "黑屏" in capture:
            message = "没有获取到游戏画面。\n请保持游戏窗口可见，或切换采集方式。"
        elif "已停止" in capture:
            message = "已停止采集"
        elif "采集错误" in capture or "未收到首帧" in capture:
            message = "暂时无法获取画面。\n请停止后重新开始，或切换采集方式。"
        elif "BLOCKED" in text or "等待" in text:
            message = "向听未知，暂时无法推荐。\n" + self.blocked_detail.get()
        else:
            import re
            message = re.sub(r"\b(?:[MPS][1-9]|[ESWNRGB])\b",
                             lambda match: self._tile_label(match.group()), text)
            message = message.replace("向听提示：", "").replace("Executor OFF", "")
            message = message.replace("POST_DRAW", "摸牌后").replace("BLOCKED", "暂不可用")
        if "BLOCKED" in text or "等待" in text:
            level = "向听　—"
        else:
            level, message = advice_lines(message)
        if "primary_hint" in vars(self):
            primary, message = recommendation_parts(message) if level.startswith("打后") else ("", message)
            self.primary_hint.set(primary)
        self.shanten_line.set(level)
        self.simple_hint.set(message)

    def open_assistant(self):
        if self.assistant_window is not None and self.assistant_window.winfo_exists():
            self.assistant_window.lift()
            return
        window = self.assistant_window = tk.Toplevel(self)
        window.title("惠安麻将 · 对局辅助")
        window.geometry("460x390")
        main = self._wrapped_status(window, self.primary_hint)
        main.configure(font=("Microsoft YaHei UI", 21, "bold"), foreground="#075c56")
        main.pack(anchor="w", fill="x", padx=20, pady=(14, 6))
        self._wrapped_status(window, self.simple_hint).pack(anchor="w", fill="x", padx=20)
        ttk.Label(window, textvariable=self.hint_latency).pack(anchor="w", padx=20, pady=6)
        ttk.Label(window, textvariable=self.shanten_line, font=("", 15, "bold")).pack(anchor="w", padx=20)
        ttk.Button(window, text="人工录牌", command=self.open_manual_hand).pack(anchor="w", padx=20, pady=15)

    @staticmethod
    def _wrapped_status(parent, variable):
        label = ttk.Label(parent, textvariable=variable, wraplength=310, justify="left")
        label.bind("<Configure>", lambda event: label.configure(wraplength=max(1, event.width - 4)))
        return label

    def _build_diagnostic_details(self, parent):
        pages = ttk.Notebook(parent)
        pages.pack(fill="both", expand=True)
        status = ttk.Frame(pages, padding=10)
        report = ttk.Frame(pages, padding=10)
        pages.add(status, text="识别状态")
        pages.add(report, text="证据与版本")
        for title, variable in (
            ("录像画面与采集", self.capture_status),
            ("手牌与金牌", self.runtime_status),
            ("局号与比分", self.vision_status),
            ("向听建议", self.hint_status),
        ):
            ttk.Label(status, text=title, style="DiagnosticHeading.TLabel").pack(anchor="w", pady=(5, 2))
            self._wrapped_status(status, variable).pack(fill="x", pady=(0, 5))

        self._wrapped_status(report, self.reference_pack_status).pack(fill="x", pady=(0, 6))
        ttk.Label(report, text="版本", style="DiagnosticHeading.TLabel").pack(anchor="w")
        self._wrapped_status(report, self.version_status).pack(fill="x", pady=(4, 10))
        ttk.Label(report, text="证据位置", style="DiagnosticHeading.TLabel").pack(anchor="w")
        ttk.Entry(report, state="readonly", textvariable=self.evidence_status, width=30).pack(
            fill="x", pady=(4, 10)
        )
        actions = ttk.Frame(report)
        actions.pack(anchor="w")
        ttk.Button(actions, text="复制诊断摘要", command=self._copy_diagnostics).pack(side="left")
        ttk.Button(actions, text="打开程序目录", command=self._open_program_folder).pack(side="left", padx=4)

    def _open_program_folder(self):
        try:
            if not self.program_folder.is_dir():
                raise FileNotFoundError(str(self.program_folder))
            os.startfile(self.program_folder)
        except (AttributeError, OSError) as exc:
            messagebox.showerror("无法打开程序目录", str(exc), parent=self)

    def _copy_diagnostics(self):
        summary = "\n".join(variable.get() for variable in (
            self.capture_status, self.runtime_status, self.vision_status,
            self.hint_status, self.evidence_status, self.version_status,
        ))
        self.clipboard_clear()
        self.clipboard_append(summary)

    def open_diagnostics(self):
        if self.diagnostics_window is not None and self.diagnostics_window.winfo_exists():
            self.diagnostics_window.lift()
            return
        window = self.diagnostics_window = tk.Toplevel(self)
        window.title("识别诊断")
        window.geometry("650x460")
        window.minsize(420, 350)
        panel = ttk.Frame(window, padding=10)
        panel.pack(fill="both", expand=True)
        self._build_diagnostic_details(panel)

    def refresh(self):
        try:
            self.entries = windows()
            self.selector["values"] = [
                f"{title} [PID {pid} / HWND {hwnd}]"
                for hwnd, pid, title in self.entries
            ]
            if self.entries:
                index = next(
                    (i for i, entry in enumerate(self.entries) if "开心" in entry[2]),
                    0,
                )
                self.selector.current(index)
        except Exception as exc:
            self.capture_status.set(f"窗口枚举失败：{exc}")

    def _start_evidence(self):
        if self.evidence:
            return
        self.evidence = EvidenceSession(
            OUTPUT,
            metadata={
                "backend": self.backend_name,
                "target": self.target,
                "synthetic": self.demo,
                "capture_only": False,
                "advisory_only": True,
                "experimental_runtime_advisory": self.experimental_runtime_advisory,
            },
        )
        self.evidence_status.set(f"证据会话：{self.evidence.path}")
        self.evidence.mark(
            "MANUAL_ENTRY_STARTED" if self.backend_name == "MANUAL" else "CAPTURE_STARTED",
            {"backend": self.backend_name},
        )

    def start(self):
        self.stop()
        if self.evidence is not None:
            messagebox.showerror("内测未开始", "上次证据会话关闭失败，请先处理保存错误再重试。")
            return
        try:
            if self.demo:
                self.backend_name = "SYNTHETIC"
                self.target = ("synthetic", 0, "synthetic")
                self._start_evidence()
                self._begin_live_view("合成内测开始")
                self.capture_status.set("合成内测运行中")
                return

            index = self.selector.current()
            if index < 0:
                raise RuntimeError("请先选择开心麻将窗口")
            self.target = self.entries[index]
            hwnd, pid, _ = self.target
            geometry(hwnd, pid)
            self.backend_name = self.backend.get()
            self.public_reader = live_public_reader()
            self.session = CaptureSession(hwnd, pid, self.backend_name)
            self.health = FrameHealth()
            self.last_received = time.monotonic()
            self.last_rect = None
            self.public_previous = None
            self.public_frames.clear()
            self.public_disabled = False
            self.public_result_queue = queue.Queue(maxsize=1)
            self.runtime_frames.clear()
            self.runtime_motion_retry_after = None
            self.runtime_motion_retry_active = False
            self.runtime_busy = False
            self.runtime_result_queue = queue.Queue(maxsize=1)
            self.last_runtime_event_key = None
            self.runtime_status.set("Runtime Vision：等待稳定3帧")
            self.blocked_detail.set("等待采集画面和当前手牌确认。")
            self.hint_latency.set("本次提示耗时：暂无")
            self.hint_status.set("向听提示：等待可信手牌/金牌；Executor OFF")
            self._start_evidence()
            self._begin_live_view(f"实时采集开始 · {self.backend_name}")
            self.capture_status.set("正在连接窗口……")
        except Exception as exc:
            self.stop()
            messagebox.showerror("内测未开始", str(exc))

    @staticmethod
    def _tile_label(tile):
        return env.CN[tile]

    def _toggle_hand_source_trial(self):
        # In-flight reads and buffered frames belong to the previous policy.
        # Fence them by capture time without changing the capture epoch or
        # invalidating the user's manually selected Gold.
        self.runtime_observation_not_before = time.monotonic()
        frames = self.__dict__.get('runtime_frames')
        if frames is not None:
            frames.clear()
        self.experimental_edge_seams = self.single_source_hand_trial.get()
        pipeline = self.__dict__.get('runtime_advice_pipeline')
        if pipeline is not None:
            pipeline.allow_unvalidated_hand_sources = self.single_source_hand_trial.get()
            pipeline.opening_tracker.reset()
            if pipeline.stability_tracker is not None:
                pipeline.stability_tracker.reset()
        self.blocked_detail.set("模式已切换，等待当前手牌重新确认。")
        self.hint_latency.set("本次提示耗时：暂无")
        self.hint_status.set('向听提示：模式已切换，等待当前手牌重新确认')
        if self.evidence:
            self.evidence.mark('HAND_SOURCE_TRIAL_MODE', {'enabled': self.single_source_hand_trial.get()})

    def open_hand_reference_packet(self, *, replay=False):
        path = filedialog.askopenfilename(title='选择样本包解压后的 selected.json',
                                         filetypes=[('参考样本清单', '*.json')])
        if not path:
            return
        try:
            from workspace.vision.tiles_runtime_v0_2.experimental_hand_translation import with_private_hand_packet
            from workspace.vision.tiles_runtime_v0_2.runtime_reader import prepare_runtime_resources
            resources = prepare_runtime_resources(PROJECT_ROOT / 'dataset' / 'tiles_runtime_v0_2',
                self.evidence.session_id if self.evidence else None)
            adapted = with_private_hand_packet(resources, path)
            import json
            manifest = json.loads(Path(path).read_text(encoding='utf-8'))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            messagebox.showerror('样本未加载', str(exc), parent=self)
            return
        version = manifest.get('version') or manifest.get('packet_version') or Path(path).name
        message = f"素材：{version}，{len(manifest['rows'])}张，已校验"
        if replay:
            self.video_test_reference_packet = Path(path)
            self.video_test_reference_status.set(message)
            self.video_test_reference_trial.set(True)
            return
        self.experimental_hand_packet = Path(path)
        reviewed = adapted.get('experimental_training_review', {})
        self.reference_pack_status.set(message)
        self._toggle_hand_source_trial()
        self.runtime_status.set('已加载参考样本；用于内部试用，不代表识别已通过验收')
        if self.evidence:
            self.evidence.mark('PRIVATE_HAND_REFERENCE_LOADED', {'manifest': str(path),
                'version': version, 'count': len(manifest['rows']),
                'training_review_sha256': reviewed.get('registry_sha256')})

    def _refresh_manual_gold(self):
        status = self.__dict__.get('manual_gold_status')
        if status is None:
            return
        pipeline = self.__dict__.get('runtime_advice_pipeline')
        selected = pipeline.manual_gold if pipeline is not None else None
        status.set(f"本局金牌：{self._display_tile(selected.tile_id)}（手动）" if selected
                   else "本局金牌：自动识别")

    def _select_manual_gold(self, tile_id):
        pipeline = self.__dict__.get('runtime_advice_pipeline')
        if pipeline is None or not self.evidence or not (self.session or self.live_guard.active):
            raise ValueError('请先开始内测，再选择本局金牌')
        pipeline.select_manual_gold(tile_id, source_session=self.evidence.session_id,
                                    stream_epoch=self.live_guard.generation)
        self._refresh_manual_gold()
        self.ui_gold_tile, self.ui_gold_ok = tile_id, True
        self.hint_status.set('向听提示：已手动选金牌，等待当前手牌确认')
        self._refresh_health()
        self.evidence.mark('MANUAL_GOLD_SELECTED', {'gold_tile': tile_id,
            'source_kind': 'MANUAL_USER_SELECTED', 'stream_epoch': self.live_guard.generation})

    def clear_manual_gold(self):
        pipeline = self.__dict__.get('runtime_advice_pipeline')
        if pipeline is not None:
            pipeline.reset()
        self._refresh_manual_gold()
        self.ui_gold_tile, self.ui_gold_ok = None, False
        self.hint_status.set('向听提示：金牌已清除；新一局请重新选择金牌')
        self._refresh_health()
        if self.evidence:
            self.evidence.mark('MANUAL_GOLD_CLEARED')

    def open_manual_gold(self):
        window = tk.Toplevel(self)
        window.title('选择本局金牌')
        ttk.Label(window, text='只设置本局金牌，手牌和副露继续自动识别。\n换局自动清除；局号未识别时请点“下一局 / 清除金牌”。').pack(padx=16, pady=12)
        choices = {self._display_tile(tile): tile for tile in env.BASE_TILES}
        pipeline = self.__dict__.get('runtime_advice_pipeline')
        selected = pipeline.manual_gold if pipeline is not None else None
        value = tk.StringVar(value=self._display_tile(selected.tile_id) if selected else '')
        ttk.Combobox(window, state='readonly', textvariable=value,
                     values=list(choices), width=12).pack(padx=16, pady=8)
        def submit():
            try:
                self._select_manual_gold(choices.get(value.get()))
            except ValueError as exc:
                messagebox.showerror('金牌未设置', str(exc), parent=window)
                return
            window.destroy()
        ttk.Button(window, text='使用本局金牌', command=submit).pack(pady=12)

    def _start_manual_session(self):
        if self.manual_active and self.evidence is not None:
            return True
        self.stop()
        if self.evidence is not None:
            messagebox.showerror("人工模式未开始", "证据会话关闭失败，请先处理保存错误。")
            return False
        try:
            self.demo = False
            self.backend_name = "MANUAL"
            self.target = None
            self.source = {}
            self.manual_tiles = []
            self.manual_revision = 0
            self._start_evidence()
            begin_live_view = getattr(self, "_begin_live_view", None)
            if callable(begin_live_view):
                begin_live_view("人工录牌会话开始 · 非视觉识别")
            self.manual_active = True
            self.capture_status.set("人工模式：无画面采集、无自动识别；Executor OFF")
            self.runtime_status.set("Runtime Vision：人工输入未经过视觉识别")
            self.vision_status.set("PublicState：未提供完整公开牌")
            return True
        except Exception as exc:
            messagebox.showerror("人工模式未开始", str(exc))
            return False

    def open_manual_hand(self):
        if not self._start_manual_session():
            return
        dialog = tk.Toplevel(self)
        dialog.title("人工点选手牌 · 仅内部只读")
        dialog.geometry("680x540")
        dialog.transient(self)
        dialog.grab_set()
        ttk.Label(dialog, text="逐张点选自己的暗手牌（含本次摸牌）；\n"
                  "金牌和自家副露组数需单独选择。未知牌不要猜，先不要提交。"
                  ).pack(anchor="w", padx=12, pady=8)
        controls = ttk.Frame(dialog)
        controls.pack(fill="x", padx=12)
        gold = tk.StringVar(value="")
        melds = tk.StringVar(value="0")
        ttk.Label(controls, text="开出的金牌").grid(row=0, column=0)
        ttk.Combobox(controls, state="readonly", textvariable=gold,
                     values=env.BASE_TILES, width=8).grid(row=0, column=1, padx=8)
        ttk.Label(controls, text="自家副露组数").grid(row=0, column=2)
        ttk.Spinbox(controls, from_=0, to=5, textvariable=melds,
                    width=5).grid(row=0, column=3, padx=8)

        hand_view = tk.Listbox(dialog, height=4, exportselection=False)
        hand_view.pack(fill="x", padx=12, pady=6)

        def refresh():
            hand_view.delete(0, tk.END)
            for tile in self.manual_tiles:
                hand_view.insert(tk.END, f"{tile} · {self._tile_label(tile)}")
            self.hint_status.set("向听提示：BLOCKED（人工录牌已改动，请重新提交）")

        gold.trace_add("write", lambda *_: refresh())
        melds.trace_add("write", lambda *_: refresh())

        def add(tile):
            self.manual_tiles.append(tile)
            refresh()

        tile_grid = ttk.Frame(dialog)
        tile_grid.pack(fill="both", expand=True, padx=12)
        for index, tile in enumerate(env.BASE_TILES):
            ttk.Button(tile_grid, text=f"{tile} {self._tile_label(tile)}",
                       command=lambda value=tile: add(value), width=9).grid(
                           row=index // 8, column=index % 8, padx=2, pady=3
                       )

        def remove_selected():
            selected = hand_view.curselection()
            if selected:
                self.manual_tiles.pop(selected[0])
                refresh()

        def submit():
            try:
                snapshot, hint = evaluate_manual_input(
                    session_id=self.evidence.session_id,
                    revision=self.manual_revision + 1,
                    captured=time.monotonic(),
                    hand=tuple(self.manual_tiles), gold_tile=gold.get() or None,
                    own_meld_count=int(melds.get()),
                )
                self.evidence.mark("MANUAL_TABLE_SNAPSHOT", {
                    "input_source": "USER_ENTERED_UNVERIFIED",
                    "snapshot": asdict(snapshot), "hint": asdict(hint),
                    "official_ai_reward_eligible": False,
                    "safe_for_executor": False,
                }, source={"manual_revision": snapshot.stream_epoch})
            except (ValueError, RuntimeError, OSError) as exc:
                messagebox.showerror("人工录牌未提交", str(exc))
                return
            self.manual_revision = snapshot.stream_epoch
            self.runtime_status.set(
                f"人工输入：{len(snapshot.own_hand)}张，金={snapshot.gold_tile or '?'}，"
                f"自家副露{len(snapshot.melds[0])}组；{hint.status}；非视觉识别"
            )
            self.hint_status.set("人工未核验 · " + self._format_shanten_hint(hint))
            self._update_snapshot_view(snapshot, hint, source_label="manual")
            dialog.destroy()

        buttons = ttk.Frame(dialog)
        buttons.pack(fill="x", padx=12, pady=8)
        ttk.Button(buttons, text="移除选中牌（弃牌后更新）",
                   command=remove_selected).pack(side="left", padx=4)
        ttk.Button(buttons, text="提交当前快照", command=submit).pack(side="right")
        refresh()

    def open_manual_score(self):
        if self.evidence is None:
            messagebox.showinfo("尚无证据会话", "请先开始内测或点击人工录牌。")
            return
        dialog = tk.Toplevel(self)
        dialog.title("人工录分 · 规则仍为 UNKNOWN")
        dialog.transient(self)
        dialog.grab_set()
        ttk.Label(dialog, text="仅录入画面上的前后分数；不按未确认规则自动结算。"
                  ).grid(row=0, column=0, columnspan=2, padx=12, pady=8)
        fields = {}
        for index, (key, label) in enumerate((
            ("before_self", "之前我方"), ("before_opponent", "之前对方"),
            ("after_self", "之后我方"), ("after_opponent", "之后对方"),
        ), start=1):
            ttk.Label(dialog, text=label).grid(row=index, column=0, padx=8, pady=4)
            entry = ttk.Entry(dialog, width=18)
            entry.grid(row=index, column=1, padx=8, pady=4)
            fields[key] = entry
        rule = tk.StringVar(value="")
        ttk.Label(dialog, text="未确认规则 ID").grid(row=5, column=0, padx=8)
        ttk.Combobox(dialog, textvariable=rule, width=32, values=(
            "settlement.qiangjin_full", "settlement.sanjindao_full",
            "settlement.eight_flower_real",
        )).grid(row=5, column=1, padx=8, pady=4)

        def submit():
            try:
                row = observed_score_entry(
                    scores_before=(int(fields["before_self"].get()),
                                   int(fields["before_opponent"].get())),
                    scores_after=(int(fields["after_self"].get()),
                                  int(fields["after_opponent"].get())),
                    unresolved_rule_id=rule.get(),
                )
                self.evidence.mark("MANUAL_SCORE_OBSERVATION", row,
                                   source={"input_origin": "user_entered",
                                           **self.source})
            except (ValueError, RuntimeError, OSError) as exc:
                messagebox.showerror("人工分数未保存", str(exc))
                return
            self.evidence_status.set(
                f"人工录分已保存：我方{row['score_delta'][0]:+d}；"
                "仅观察，不作规则结算"
            )
            dialog.destroy()

        ttk.Button(dialog, text="保存观察分数（不落规则账）",
                   command=submit).grid(row=6, column=0, columnspan=2, pady=12)

    def _ensure_auto_recorder(self):
        if (
            not self.auto_record.get()
            or self.auto_recorder is not None
            or self.evidence is None
            or self.frame is None
        ):
            return
        try:
            detector = TemplatePhaseDetector.from_project_evidence(PROJECT_ROOT)
            self.auto_recorder = AutoHandRecorder(
                self.evidence.recordings_path,
                self._recording_metadata,
                detector,
                pre_roll_seconds=10,
                post_roll_seconds=5,
            )
            self.evidence.mark("AUTO_RECORDING_ARMED")
        except Exception as exc:
            self.evidence.mark(
                "AUTO_RECORDING_UNAVAILABLE",
                {"error": f"{type(exc).__name__}: {exc}"},
            )
            self.evidence_status.set(f"自动按局录制不可用：{exc}")

    def _recording_metadata(self):
        return {
            "hint_alpha": True,
            "project_version": PROJECT_VERSION,
            "executor_enabled": False,
            "session_id": self.evidence.session_id if self.evidence else None,
            "backend": self.backend_name,
            "target": self.target,
            "rule_snapshot_id": DEFAULT_RULE_SNAPSHOT.fingerprint,
            "agent_version": CURRENT_AGENT_VERSION,
        }

    def _invalidate_advice(self, reason):
        self.live_guard.invalidate()
        self.runtime_frames.clear()
        self.runtime_motion_retry_after = None
        self.runtime_motion_retry_active = False
        self.public_frames.clear()
        # Detach stale results while retaining handles to any running workers.
        self.runtime_busy = False
        self.runtime_result_queue = queue.Queue(maxsize=1)
        self.last_runtime_started = float("-inf")
        self.last_runtime_event_key = None
        self.public_busy = False
        self.public_result_queue = queue.Queue(maxsize=1)
        self.public_previous = None
        self.public_view = None
        self.last_public_started = float("-inf")
        self.ui_hand_number = None
        self.ui_remaining_tiles = None
        self.ui_score_pair = None
        self.ui_gold_tile = None
        self.ui_hand_number_ok = False
        self.ui_hand_ok = False
        self.ui_gold_ok = False
        for name, text in (
            ("vision_status", "PublicState：等待当前画面"),
            ("runtime_status", "Runtime Vision：等待当前画面"),
            ("table_hand_status", "我的手牌：UNKNOWN"),
            ("table_meld_status", "我的副露：UNKNOWN"),
        ):
            variable = vars(self).get(name)
            if variable is not None:
                variable.set(text)
        if hasattr(self, "turn_status"):
            self.turn_status.set(f"当前状态：UNKNOWN（{reason}）")
        if hasattr(self, "blocked_detail"):
            self.blocked_detail.set(reason)
        if hasattr(self, "hint_latency"):
            self.hint_latency.set("本次提示耗时：暂无")
        self.hint_status.set(f"向听提示：BLOCKED（{reason}）；Executor OFF")
        if "match_header_status" in vars(self):
            self._refresh_header()
        refresh_health = getattr(self, "_refresh_health", None)
        if callable(refresh_health):
            refresh_health()

    def stop(self):
        if getattr(self, "video_test_running", False):
            self.video_test_stop.set()
        self._invalidate_advice("采集已停止")
        self.manual_active = False
        errors = []
        if self.auto_recorder:
            automatic, self.auto_recorder = self.auto_recorder, None
            try:
                path = automatic.close("Hint Alpha停止")
                if path and self.evidence:
                    self.evidence.mark("AUTO_RECORDING_CLOSED", {"path": str(path)})
            except Exception as exc:
                errors.append(f"录像关闭失败：{type(exc).__name__}: {exc}")
        if self.session:
            session, self.session = self.session, None
            try:
                session.close()
            except Exception as exc:
                errors.append(f"采集关闭失败：{type(exc).__name__}: {exc}")
        if self.evidence:
            evidence = self.evidence
            try:
                if errors:
                    evidence.mark("SHUTDOWN_FAILED", {"errors": list(errors)})
                evidence.close("capture_stopped_with_errors" if errors else "capture_stopped")
            except Exception as exc:
                errors.append(f"证据关闭失败：{type(exc).__name__}: {exc}")
            else:
                self.evidence = None
        self.frame = None
        self.canvas.delete("all")
        self.capture_status.set("已停止；保存失败" if errors else "已停止")
        refresh_health = getattr(self, "_refresh_health", None)
        if callable(refresh_health):
            refresh_health()
        if errors:
            self.evidence_status.set("；".join(errors))

    def _public_worker(self, images, previous, source, output_queue, reader=None):
        started = time.monotonic()
        try:
            # Bind the reader to the session which supplied these frames.
            if reader is None:
                reader = self.public_reader
            result = reader.read_window(
                images, previous=previous, minimum_votes=2
            )
            payload = ("ok", result)
        except OCRExecutableMissing as exc:
            payload = ("unavailable", f"{type(exc).__name__}: {exc}")
        except Exception as exc:
            payload = ("error", f"{type(exc).__name__}: {exc}")
        try:
            output_queue.put_nowait((*payload, source, time.monotonic() - started))
        except queue.Full:
            pass

    def _schedule_public_read(self, now):
        worker = self.public_worker_thread
        if (
            self.public_disabled
            or self.public_busy
            or (worker is not None and worker.is_alive())
            or len(self.public_frames) < 3
            or now - self.last_public_started < 1.5
        ):
            return
        images = tuple(image.copy() for image in self.public_frames)
        worker = threading.Thread(
            target=self._public_worker,
            args=(images, self.public_previous, dict(self.source), self.public_result_queue, self.public_reader),
            daemon=True,
        )
        worker.start()
        self.public_worker_thread = worker
        self.public_busy = True
        self.last_public_started = now

    def _runtime_worker(self, samples, session_id, generation, captured, output_queue):
        try:
            started = time.monotonic()
            # Lazy import keeps non-Vision Hint Alpha utilities importable
            # without forcing OpenCV into every core-only process.
            from workspace.vision.tiles_runtime_v0_2.runtime_reader import (
                BurstGoldCache, read_stable_frames,
            )

            frame_ids = tuple(sample[0] for sample in samples)
            images = tuple(sample[-1] for sample in samples)
            reader_kwargs = {'geometry_cache': {}, 'gold_cache': BurstGoldCache()}
            edge_seams = self.__dict__.get('experimental_edge_seams', False)
            packet = self.__dict__.get('experimental_hand_packet') if edge_seams else None
            if packet or edge_seams:
                from workspace.vision.tiles_runtime_v0_2.runtime_reader import prepare_runtime_resources
                from workspace.vision.tiles_runtime_v0_2.experimental_hand_translation import cached_private_hand_packet
                resources = dict(prepare_runtime_resources(PROJECT_ROOT / 'dataset' / 'tiles_runtime_v0_2', session_id))
                if packet:
                    resources = cached_private_hand_packet(resources, packet)
                if edge_seams:
                    from workspace.vision.tiles_runtime_v0_2.local_meld_trial import with_local_meld_trial
                    resources = with_local_meld_trial(resources)
                reader_kwargs['resources'] = resources
            # Geometry is shared read-only by both identity reads.
            from workspace.vision.tiles_runtime_v0_2.dynamic_geometry import detect_dynamic_geometry
            detector = reader_kwargs.get('resources', {}).get('geometry_detector', detect_dynamic_geometry)
            for frame_id, image in zip(frame_ids, images):
                reader_kwargs['geometry_cache'][(session_id, frame_id)] = detector(
                    image, frame=frame_id, session=session_id)
            def read_identity(identity_frame_id=None):
                return read_stable_frames(
                    images, PROJECT_ROOT / 'dataset' / 'tiles_runtime_v0_2',
                    frame_ids=frame_ids, session=session_id, confidence_threshold=0.82,
                    identity_frame_id=identity_frame_id, **reader_kwargs)
            if all(len(sample) == 3 for sample in samples):
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=2) as executor:
                    current_future = executor.submit(read_identity)
                    prior_future = executor.submit(read_identity, frame_ids[-2])
                    report = current_future.result()
                    prior = prior_future.result()
                if not report['geometry_untrusted']:
                    prior['stream_epoch'] = generation
                    report['prior_identity_report'] = prior
                    report['prior_identity_captured'] = samples[-2][1]
            else:
                report = read_identity()
            from .video_test import possible_action_pair, action_pair_label, control_area_clear
            report["possible_action_pair"] = possible_action_pair(images[-1])
            if report["possible_action_pair"]:
                report["possible_action_label"] = action_pair_label(images[-1])
            report["control_area_clear"] = (
                not report["possible_action_pair"] and len(images) >= 2
                and frame_ids[-2] < frame_ids[-1]
                and all(control_area_clear(img) for img in images[-2:]))
            if report["control_area_clear"]:
                from .video_test import central_action_overlay
                if any(central_action_overlay(img) for img in images[-2:]):
                    report["central_action_overlay"] = True
                else:
                    report["controls_clear_since"] = samples[-2][1]
            report["experimental_edge_seams"] = edge_seams
            report["stream_epoch"] = generation
            report["runtime_ready_monotonic"] = time.monotonic()
            report["runtime_elapsed_seconds"] = report["runtime_ready_monotonic"] - started
            payload = ("ok", session_id, generation, captured, report)
        except Exception as exc:
            payload = ("error", session_id, generation, captured, f"{type(exc).__name__}: {exc}")
        try:
            output_queue.put_nowait(payload)
        except queue.Full:
            pass

    def _schedule_runtime_read(self, now):
        not_before = self.__dict__.get('runtime_observation_not_before', float('-inf'))
        trial = self.__dict__.get('single_source_hand_trial')
        trial_enabled = trial is not None and trial.get()
        interval = 0.3 if trial_enabled else 0.4
        retry_after = self.__dict__.get('runtime_motion_retry_after')
        # One shorter wait after motion. The previous endpoint may supply
        # geometry only; both identity reads must come from newer captures.
        early = (trial_enabled and retry_after is not None and retry_after > not_before
                 and now < self.last_runtime_started + interval
                 and len(self.runtime_frames) == 3
                 and self.live_guard.active and self.live_guard.last_result == retry_after
                 and retry_after <= self.runtime_frames[0][1] < self.runtime_frames[1][1]
                 < self.runtime_frames[2][1] == now)
        if early:
            interval = 0.2
        worker = self.runtime_worker_thread
        if (
            self.demo
            or self.runtime_busy
            or (worker is not None and worker.is_alive())
            or len(self.runtime_frames) < 3
            or now < self.last_runtime_started + interval
            or self.evidence is None
            or any(sample[1] <= not_before for sample in self.runtime_frames)
        ):
            return
        samples = tuple(
            (sequence, frame_captured, image.copy())
            for sequence, frame_captured, image in self.runtime_frames
        )
        worker = threading.Thread(
            target=self._runtime_worker,
            args=(samples, self.evidence.session_id, self.live_guard.generation,
                  self.live_guard.last_frame, self.runtime_result_queue),
            daemon=True,
        )
        worker.start()
        self.runtime_worker_thread = worker
        self.runtime_busy = True
        self.last_runtime_started = now
        self.runtime_motion_retry_after = None
        self.runtime_motion_retry_active = early
        return worker

    def _poll_runtime_result(self, worker, results):
        # Tk thread only. A regular tick may already have consumed this result,
        # replaced the worker, or detached this queue after a capture reset.
        if (not self.runtime_busy or self.runtime_worker_thread is not worker
                or self.runtime_result_queue is not results):
            return
        if results.empty():
            if worker.is_alive():
                self.after(20, self._poll_runtime_result, worker, results)
            return
        try:
            self._drain_live_results()
        except Exception as exc:
            self._capture_error(exc)

    @staticmethod
    def _format_shanten_hint(result):
        if not result.allowed:
            issues = ",".join(result.issues[:3]) or "snapshot_untrusted"
            return f"向听提示：BLOCKED（{issues}）"

        if result.phase == "ACTION_PROMPT":
            return "检测到操作按钮，请先确认是否可自摸或胡牌，暂不推荐弃牌。"

        if result.phase == "PRE_DRAW":
            if result.effective_tiles:
                effective = " ".join(
                    f"{item.tile}×{item.remaining}"
                    for item in result.effective_tiles[:8]
                )
                if len(result.effective_tiles) > 8:
                    effective += " …"
                return (
                    f"向听提示：{result.shanten}向听 | 摸牌后再推荐弃牌 | "
                    f"有效牌 {effective} | 公开剩余张数已启用"
                )
            return (
                f"向听提示：{result.shanten}向听 | 摸牌后再推荐弃牌 | "
                "仅结构计算；公开牌未完全可信"
            )

        if result.phase == "POST_DRAW_COMPLETE":
            return "向听提示：普通结构已完成；仍需规则层确认是否可胡"

        if result.phase == "POST_DRAW":
            choices = []
            for item in result.best_discards[:8]:
                text = f"{item.discard}(向听{item.shanten}"
                if item.total_live_copies is not None:
                    text += f",活{item.total_live_copies}"
                choices.append(text + ")")
            suffix = " …" if len(result.best_discards) > 8 else ""
            mode = (
                "公开剩余张数已启用"
                if result.visible_remainders_used
                else "仅结构最小向听"
            )
            return f"向听提示：可考虑 {' '.join(choices)}{suffix} | {mode}"

        return "向听提示：状态暂不可解释；不输出建议"

    @staticmethod
    def _format_runtime_advice(advisory, *, experimental, promoted, action_pair=False, action_label=None):
        # Missing trusted inputs are an actual Vision abstention, even when
        # Runtime has not passed its formal promotion gate. Surface the cause.
        if not advisory.hint.allowed:
            return HintAlphaApp._format_shanten_hint(advisory.hint)
        if not advisory.display_allowed:
            return (
                "向听提示：BLOCKED（Runtime Vision尚未正式promotion；"
                "仅可用开发开关做内部验证）"
            )
        prefix = "实验 " if experimental and not promoted else ""
        if getattr(advisory, 'hand_source_trial', False) or getattr(advisory, 'gold_source_trial', False):
            prefix = "试用（牌面来源未验证） "
        if "basic_hand_number_unreadable" in (getattr(advisory.hint, "issues", ()) or ()):
            prefix += "局号未读出 · 仅基础建议 "
        if getattr(advisory.hint, "phase", None) == "POST_DRAW_COMPLETE":
            from .video_test import completion_message
            return prefix + "向听提示：" + completion_message(action_pair, action_label)
        if getattr(advisory.hint, "phase", None) == "POST_DRAW" and not action_pair:
            from .discard_priority import live_priority
            ranked = live_priority(advisory)
            if ranked:
                return prefix + "向听提示：" + ranked
        return prefix + HintAlphaApp._format_shanten_hint(advisory.hint)

    def _clear_pass_review(self, *_):
        self._pass_key = self._pass_hand = self._pass_text = self._pass_seen_at = None
        button = self.__dict__.get('pass_review_button')
        if button is not None:
            button.configure(state="disabled")

    def _show_live_hint(self, message):
        self._writing_live_hint = True
        try:
            self.hint_status.set(message)
        finally:
            self._writing_live_hint = False

    def _reset_nonlive_review(self, *_):
        if not self.__dict__.get('_writing_live_hint'):
            self._clear_pass_review()

    def _pass_prompt_fresh(self, now):
        # New hand results cannot renew an old action prompt.
        seen = self._pass_seen_at
        return seen is not None and 0 <= now - seen <= self.live_guard.max_age

    def _review_after_pass(self):
        # Explicit user confirmation, never an action on the game window.
        hand = self.__dict__.get('_pass_hand')
        guard = self.live_guard
        now = time.monotonic()
        if (not hand or not guard.active or guard.last_result is None or guard.stale(now)
                or not self._pass_prompt_fresh(now) or self._pass_key[0] != guard.generation):
            self._clear_pass_review()
            return
        from .current_snapshot_advisor import _structural_best_discards
        tiles, gold, meld_count = hand
        choices = _structural_best_discards(tiles, gold_tile=gold, open_melds=meld_count)
        now = time.monotonic()
        if guard.stale(now) or not self._pass_prompt_fresh(now):
            self._clear_pass_review()
            return
        if not choices:
            return
        names = "、".join(self._tile_label(item.discard) for item in choices)
        self._pass_text = f"已手动确认过牌 · 仅按牌型计算，{choices[0].shanten}向听候选：{names}"
        self._show_live_hint(self._pass_prefix + self._pass_text)
        self.pass_review_button.configure(state="disabled")

    def _completion_review(self, snapshot, result, allowed, pair, label, message, *, clear_since):
        button = self.__dict__.get('pass_review_button')
        if button is None:
            return message
        if not (allowed and result.phase == "POST_DRAW_COMPLETE" and snapshot.hand_trusted
                and snapshot.gold_trusted and snapshot.gold_tile and snapshot.meld_trusted[0]
                and not self.manual_active):
            self._clear_pass_review()
            return message
        hand = (tuple(snapshot.own_hand), snapshot.gold_tile, len(snapshot.melds[0]))
        key = (self.live_guard.generation, hand, snapshot.melds)
        if pair or key != self._pass_key:
            self._clear_pass_review()
            if pair and label in ("自摸", "游金"):
                self._pass_key = key
                self._pass_seen_at = self.live_guard.last_result
            return message
        now = time.monotonic()
        captured = self.live_guard.last_result
        if not self._pass_text and not self._pass_prompt_fresh(now):
            self._clear_pass_review()
            return message
        if not (clear_since is not None and captured is not None
                and self._pass_seen_at < clear_since < captured <= now
                # A win animation can start just after the controls disappear.
                and captured - self._pass_seen_at >= 0.35
                and now - clear_since <= self.live_guard.max_age):
            if self._pass_text:
                self._clear_pass_review()
                return message
            self._pass_hand = None
            button.configure(state="disabled")
            return message
        # The controls disappeared on a later accepted sample of the same hand.
        # This alone is not evidence that the player chose to pass.
        self._pass_hand = hand
        self._pass_prefix = message.partition("向听提示：")[0]
        if self._pass_text:
            return self._pass_prefix + self._pass_text
        button.configure(state="normal")
        return message

    def _consume_runtime_result(self):
        try:
            kind, source_session, generation, captured, value = self.runtime_result_queue.get_nowait()
        except queue.Empty:
            return
        self.runtime_busy = False
        current_session = self.evidence.session_id if self.evidence else None
        guard = self.live_guard
        if source_session != current_session or not guard.active or generation != guard.generation:
            return
        if captured <= self.__dict__.get('runtime_observation_not_before', float('-inf')):
            return
        now = time.monotonic()
        if not guard.accepts(generation, captured, now):
            age = now - captured
            if kind == "ok" and math.isfinite(age) and age > guard.max_age:
                frames = value.get("frames", ())
                worker_seconds = value.get("runtime_elapsed_seconds")
                self.runtime_status.set(
                    "Runtime Vision：结果超时，已丢弃\n"
                    + runtime_timing_text(worker_seconds, age)
                )
                # A first late result has no previous hint for the expiry timer to clear.
                # Never replace a newer live result or an active manual review.
                if guard.last_result is None and not self.__dict__.get("manual_active", False):
                    self.blocked_detail.set(
                        f"识别超时，画面已过去 {age:.2f} 秒（上限 {guard.max_age:g} 秒）。"
                        "已跳过，正在识别新画面。"
                    )
                    self.hint_latency.set(f"识别超时 · {age * 1000:.0f} 毫秒")
                    self.hint_status.set("向听提示：BLOCKED（识别超时）")
                if self.evidence:
                    self.evidence.mark(
                        "RUNTIME_RESULT_TOO_OLD",
                        {
                            "capture_age_seconds": age,
                            "runtime_elapsed_seconds": worker_seconds,
                            "freshness_limit_seconds": guard.max_age,
                        },
                        source={"sequence": frames[-1] if frames else None, "monotonic": captured},
                    )
            return
        previous_result = guard.last_result
        guard.last_result = captured
        self.runtime_motion_retry_after = None
        if kind == "error":
            interrupt_runtime_observations()
            self.runtime_status.set(f"Runtime Vision暂不可用：{value}")
            self.ui_hand_ok = False
            self.ui_gold_ok = False
            self.turn_status.set("当前状态：UNKNOWN（Runtime Vision错误）")
            self._refresh_health()
            self.blocked_detail.set("识别出现错误，请停止后重新开始并查看诊断信息。")
            self.hint_latency.set("本次提示耗时：暂无")
            self.hint_status.set("向听提示：BLOCKED（Runtime Vision错误）")
            event_key = ("error", value)
            if self.evidence and event_key != self.last_runtime_event_key:
                self.evidence.mark("RUNTIME_VISION_ERROR", {"error": value})
                self.last_runtime_event_key = event_key
            return

        report = value
        trial_var = self.__dict__.get('single_source_hand_trial')
        experimental = self.experimental_runtime_advisory or bool(trial_var and trial_var.get())
        from .live_guard import eligible_prior_identity
        prior = eligible_prior_identity(report, captured=captured,
            previous_captured=previous_result, now=time.monotonic(),
            max_age=self.live_guard.max_age)
        if (prior is not None and report['prior_identity_captured'] >
                self.__dict__.get('runtime_observation_not_before', float('-inf'))):
            evaluate_runtime_report(prior, captured=report['prior_identity_captured'],
                                    experimental=experimental)
        advisory = evaluate_runtime_report(
            report, captured=captured,
            experimental=experimental,
        )
        snapshot, result = advisory.snapshot, advisory.hint
        issues = ",".join(result.issues[:4]) or "none"
        global_coverage = report.get("standard_class_coverage") or {}
        domains = report.get("classification_domain_coverage") or {}
        concealed_coverage = domains.get("concealed_identity") or global_coverage
        concealed_missing = ",".join(
            concealed_coverage.get("missing") or ()
        ) or "none"
        self.runtime_status.set(
            "Runtime Vision："
            f"{result.status} 手牌={len(snapshot.own_hand)} "
            f"金={snapshot.gold_tile or '?'} "
            f"concealed_missing={concealed_missing} "
            f"issues={issues}\n"
            + runtime_timing_text(report.get("runtime_elapsed_seconds"), now - captured)
        )
        self._update_snapshot_view(snapshot, result, source_label="runtime")
        runtime_promoted_for_hint = report.get("safe_for_hint") is True
        display_allowed = advisory.display_allowed
        motion_retry = self.__dict__.get('runtime_motion_retry_active', False)
        from .video_test import isolated_draw_gap, short_hand_gap
        draw_gap = (not display_allowed and not report.get("geometry_untrusted")
                    and not snapshot.hand_trusted
                    and isolated_draw_gap(snapshot.own_hand, report.get("components")))
        retry_reason = None
        if not display_allowed and not motion_retry and trial_var is not None and trial_var.get():
            if report.get('geometry_untrusted') is True:
                if 'layout_not_stable_across_frames' in (report.get('geometry_issues') or ()):
                    retry_reason = 'layout'
            elif draw_gap:
                retry_reason = "draw_identity"
            elif (not snapshot.hand_trusted and snapshot.gold_trusted
                  and short_hand_gap(snapshot.own_hand, report.get("components"), result.issues)):
                retry_reason = "short_hand"
            elif snapshot.hand_trusted and 'concealed_hand_count_invalid' in result.issues:
                # Use the replay priority order so a conflicting or unstable
                # identity cannot request an early count check.
                from .replay_smoke import _primary_advice_blocker
                blocker = _primary_advice_blocker({
                    'snapshot': {'hand_trusted': snapshot.hand_trusted},
                    'hint': {'issues': result.issues, 'allowed': result.allowed},
                })
                if blocker == 'concealed_hand_count':
                    retry_reason = blocker
            if retry_reason:
                self.runtime_motion_retry_after = captured
        self.blocked_detail.set(blocked_guidance(result.issues,
            geometry_untrusted=bool(report.get("geometry_untrusted")),
            promotion_blocked=result.allowed and not display_allowed))
        if draw_gap:
            self.blocked_detail.set("摸牌尚未确认，等待牌面稳定后重新识别。")
        action_pair = (display_allowed and result.phase == "POST_DRAW_COMPLETE"
                       and report.get("possible_action_pair") is True)
        action_label = report.get("possible_action_label") if action_pair else None
        message = self._format_runtime_advice(
            advisory, experimental=experimental, action_pair=action_pair,
            action_label=action_label, promoted=runtime_promoted_for_hint)
        if display_allowed and result.phase == "POST_DRAW" and guard.stale(time.monotonic()):
            self._expire_runtime_advice()
            return
        self.hint_latency.set(capture_to_hint_text(captured, time.monotonic(), displayed=display_allowed))
        self._show_live_hint(self._completion_review(
            snapshot, result, display_allowed and not report.get("central_action_overlay"),
            action_pair, action_label, message,
            clear_since=report.get("controls_clear_since") if report.get("control_area_clear") is True else None))

        event_key = (
            result.status,
            result.phase,
            result.shanten,
            display_allowed,
            retry_reason, motion_retry, action_pair, action_label,
            tuple((item.discard, item.shanten) for item in result.best_discards),
            snapshot.gold_tile,
            snapshot.own_hand,
            snapshot.melds,
            snapshot.meld_trusted,
            result.issues,
        )
        if self.evidence and event_key != self.last_runtime_event_key:
            self.evidence.mark(
                "CURRENT_SNAPSHOT_HINT",
                {
                    "status": result.status,
                    "phase": result.phase,
                    "shanten": result.shanten,
                    "hand": list(snapshot.own_hand),
                    "gold_tile": snapshot.gold_tile,
                    "hand_trusted": snapshot.hand_trusted,
                    "melds": snapshot.melds,
                    "meld_trusted": snapshot.meld_trusted,
                    "opening_fact": asdict(advisory.opening_fact),
                    "hand_source_trial": advisory.hand_source_trial,
                    "gold_source_trial": advisory.gold_source_trial,
                    "runtime_frames": report.get("frames", []),
                    "motion_recovery": motion_retry,
                    "early_check_requested": retry_reason,
                    "possible_completion_action_pair": action_pair,
                    "possible_action_label": action_label,
                    "captured_monotonic": captured,
                    "runtime_elapsed_seconds": report.get("runtime_elapsed_seconds"),
                    "result_queue_wait_seconds": (
                        max(0., now - report["runtime_ready_monotonic"])
                        if "runtime_ready_monotonic" in report else None
                    ),
                    "identity_rejections": {
                        region: [
                            item.get("identity_reason", "missing")
                            for item in report.get("components", ())
                            if item.get("region_candidate") in regions
                            and item.get("identity_reason") != "accepted"
                        ]
                        for region, regions in (
                            ("hand", {"hand", "draw_visual"}),
                            ("meld", {"meld"}),
                        )
                    },
                    "best_discards": [
                        {
                            "tile": item.discard,
                            "shanten": item.shanten,
                            "live": item.total_live_copies,
                        }
                        for item in result.best_discards
                    ],
                    "issues": list(result.issues),
                    "runtime_safe_for_hint": runtime_promoted_for_hint,
                    "experimental_runtime_advisory": self.experimental_runtime_advisory,
                    "display_allowed": display_allowed,
                    "safe_for_executor": False,
                },
                source=self.source,
            )
            self.last_runtime_event_key = event_key

    def _public_state_failed(self, observation=None):
        """Optional live-entry hook for an unresolved public observation."""

    def _clear_public_observation(self, observation=None):
        self.public_view = None
        self.ui_hand_number = None
        self.ui_remaining_tiles = None
        self.ui_score_pair = None
        self.ui_hand_number_ok = False
        if observation is None:
            self._public_state_failed()
        else:
            self._public_state_failed(observation)
        self._refresh_header()
        self._refresh_health()

    def _apply_public_observation(self, observation):
        visible = observation
        if "score_changed_inside_hand" in observation.issues:
            visible = replace(visible, top_right_score=None, bottom_left_score=None)
        if "remaining_increased_inside_hand" in observation.issues:
            visible = replace(visible, remaining_tiles=None)

        # A missing or rejected field must not erase the next read's baseline.
        previous = self.public_previous
        baseline = visible
        if previous is not None and previous.hand_number is not None and (
            previous.hand_number == visible.hand_number
        ):
            if visible.score_pair is None:
                baseline = replace(
                    baseline,
                    top_right_score=previous.top_right_score,
                    bottom_left_score=previous.bottom_left_score,
                )
            if visible.remaining_tiles is None:
                baseline = replace(baseline, remaining_tiles=previous.remaining_tiles)

        self.public_previous = baseline
        self._update_public_view(visible)
        self.vision_status.set(
            "PublicState："
            f"比分={visible.score_pair} "
            f"第{visible.hand_number or '?'}局 "
            f"余牌={visible.remaining_tiles} "
            f"issues={','.join(visible.issues) or 'none'}"
        )
        return visible

    def _consume_public_result(self):
        try:
            kind, value, source, elapsed = self.public_result_queue.get_nowait()
        except queue.Empty:
            return
        self.public_busy = False
        if kind in {"error", "unavailable"}:
            self.vision_status.set(f"PublicState暂不可用：{value}")
            self._clear_public_observation()
            if kind == "unavailable":
                self.public_disabled = True
            if self.evidence:
                self.evidence.mark(
                    "PUBLIC_STATE_ERROR", {"error": value, "ocr_elapsed_seconds": elapsed},
                    source=source,
                )
            return
        observation = value.observation
        captured = source.get("monotonic")
        age = (
            time.monotonic() - captured
            if isinstance(captured, (int, float)) and math.isfinite(captured)
            else None
        )
        previous_hand = self.public_previous.hand_number if self.public_previous else None
        rejection_reason = None
        if age is None or age < 0:
            rejection_reason = "OCR 采集时间无效"
        elif age > PUBLIC_STATE_MAX_CAPTURE_AGE_SECONDS:
            rejection_reason = "OCR 结果已过期"
        elif (
            public_hand_boundary_pending(previous_hand, observation)
            and not confirmed_public_hand_boundary(previous_hand, observation)
        ):
            rejection_reason = "局号尚未确认"
        if rejection_reason:
            if rejection_reason == "局号尚未确认" and observation.hand_number is None:
                self._clear_public_observation(observation)
            else:
                self._clear_public_observation()
            self.vision_status.set(f"PublicState：{rejection_reason}，等待当前画面")
        else:
            visible = self._apply_public_observation(observation)
            has_public_reading = any(value is not None for value in (
                visible.hand_number, visible.score_pair, visible.remaining_tiles,
            ))
            self.public_view = (visible, source) if has_public_reading else None
        if self.evidence:
            self.evidence.mark(
                "PUBLIC_STATE",
                {
                    "observation": asdict(observation),
                    "ocr_elapsed_seconds": elapsed,
                    "capture_age_seconds": age,
                    "accepted_for_live_view": rejection_reason is None,
                    "live_view_rejection_reason": rejection_reason,
                },
                source=source,
            )

    def _expire_public_observation(self, now):
        if self.public_view is None:
            return
        _, source = self.public_view
        age = now - source["monotonic"]
        if age <= PUBLIC_STATE_MAX_CAPTURE_AGE_SECONDS:
            return
        self._clear_public_observation()
        self.vision_status.set("PublicState：当前读数已过期，等待识别更新")
        if self.evidence:
            self.evidence.mark(
                "PUBLIC_STATE_EXPIRED", {"capture_age_seconds": age}, source=source
            )

    def accept(self, item):
        _, sequence, captured, wall_time, size, pixels, rect = item
        self.frame = Image.frombytes("RGB", size, pixels)
        self.last_received = captured
        self.source = {
            "sequence": sequence,
            "monotonic": captured,
            "unix_time": wall_time,
            "rect": rect,
            "size": size,
        }
        health = self.health.inspect(self.frame, captured)
        self.black = health["black"]
        if self.black:
            self._invalidate_advice("黑屏")
            self.capture_status.set("疑似黑屏：停止给提示并保留证据")
            if self.evidence:
                self.evidence.mark("BLACK_FRAME", source=self.source)
            return
        if self.last_rect is not None and rect != self.last_rect:
            self._invalidate_advice("窗口几何变化，等待稳定帧")
        generation = self.live_guard.generation
        if not self.live_guard.observe(sequence, captured):
            self._invalidate_advice("无效采集时间")
            return
        if generation != self.live_guard.generation:
            self._invalidate_advice("采集序列重置")
            self.live_guard.observe(sequence, captured)
        # The queues only retain snapshots. Both schedulers copy before handing
        # pixels to their workers, and the recorder only sees the original.
        snapshot = self.frame.copy()
        self.public_frames.append(snapshot)
        self.runtime_frames.append((sequence, captured, snapshot))
        # The worker owns copies and can start while recording processes the frame.
        worker = self._schedule_runtime_read(captured)
        if worker is not None:
            self.after(20, self._poll_runtime_result, worker, self.runtime_result_queue)
        self._ensure_auto_recorder()
        if self.auto_recorder:
            path = self.auto_recorder.process(
                self.frame, self.source, captured, wall_time
            )
            if path and self.evidence:
                self.evidence.mark(
                    "HAND_RECORDING_SAVED", {"path": str(path)}, source=self.source
                )
        self._schedule_public_read(captured)
        self.capture_status.set(
            f"{self.backend_name} | {size[0]}×{size[1]} | "
            "正在采集；Executor OFF"
        )
        self._refresh_health()
        self.last_rect = rect
        self.render()

    def mark_feedback(self, category):
        if not self.evidence or self.frame is None:
            messagebox.showinfo("尚无画面", "请先开始内测并等待实时画面。")
            return
        try:
            public_state = public_state_source = public_state_age = None
            if self.public_view is not None:
                visible, public_state_source = self.public_view
                public_state_age = time.monotonic() - public_state_source["monotonic"]
                if 0 <= public_state_age <= PUBLIC_STATE_MAX_CAPTURE_AGE_SECONDS:
                    public_state = asdict(visible)
            path = self.evidence.save_frame(
                self.frame,
                category.lower(),
                source=self.source,
                payload={
                    "public_state": public_state,
                    "public_state_source": public_state_source,
                    "public_state_age_seconds": public_state_age,
                },
            )
            if category == "SETTLEMENT_PAGE":
                self.evidence.mark(
                    "SETTLEMENT_PAGE",
                    {"frame": path.relative_to(self.evidence.path).as_posix()},
                    source=self.source,
                )
            else:
                self.evidence.mark_feedback(
                    category,
                    payload={"frame": path.relative_to(self.evidence.path).as_posix()},
                    source=self.source,
                )
            self.evidence_status.set(f"已打点并保存：{path.name}")
        except Exception as exc:
            messagebox.showerror("证据未保存", str(exc))

    def render(self):
        # The diagnostic canvas is hidden during normal play. Draw the latest
        # frame on Map instead of copying and resizing every hidden capture.
        if self.frame is None or not self.canvas.winfo_viewable():
            return
        image = self.frame.copy()
        image.thumbnail(
            (
                max(1, self.canvas.winfo_width()),
                max(1, self.canvas.winfo_height()),
            )
        )
        self.photo = ImageTk.PhotoImage(image)
        self.canvas.delete("all")
        self.canvas.create_image(
            self.canvas.winfo_width() / 2,
            self.canvas.winfo_height() / 2,
            image=self.photo,
            anchor="center",
        )

    def _expire_runtime_advice(self):
        """Withdraw an old hint without destroying a still-fresh capture."""
        self.runtime_motion_retry_after = None
        expired_capture = self.live_guard.last_result
        self.live_guard.last_result = None
        interrupt_runtime_observations()
        self.ui_hand_ok = False
        self.runtime_status.set('Runtime Vision：识别结果已过期，等待当前画面')
        self.table_hand_status.set('我的手牌：UNKNOWN')
        self.table_meld_status.set('我的副露：UNKNOWN')
        self.turn_status.set('当前状态：UNKNOWN（识别结果已过期）')
        self.blocked_detail.set('识别结果已过期，等待当前手牌重新确认。')
        self.hint_latency.set('本次提示耗时：暂无')
        self.hint_status.set('向听提示：BLOCKED（识别结果已过期）')
        self._refresh_health()
        self.last_runtime_event_key = None
        if self.evidence:
            self.evidence.mark('RUNTIME_ADVICE_EXPIRED',
                {'captured_monotonic': expired_capture, 'safe_for_executor': False},
                source=self.source)

    def _drain_live_results(self):
        now = time.monotonic()
        if self.live_guard.capture_stale(now):
            self._invalidate_advice("采集画面已过期")
        elif self.live_guard.stale(now):
            self._expire_runtime_advice()
        if (self.__dict__.get('_pass_key') is not None and not self._pass_text
                and not self._pass_prompt_fresh(now)):
            self._clear_pass_review()
        self._consume_public_result()
        self._expire_public_observation(now)
        self._consume_runtime_result()

    def _capture_error(self, exc):
        if self.evidence:
            self.evidence.mark(
                "CAPTURE_ERROR", {"error": f"{type(exc).__name__}: {exc}"}
            )
        self._invalidate_advice("采集错误")
        self.capture_status.set(f"采集错误：{exc}")

    def tick(self):
        try:
            self._drain_live_results()
            self._consume_video_test_events()
            if self.demo:
                from PIL import ImageDraw

                image = Image.new("RGB", (960, 540), "#176658")
                draw = ImageDraw.Draw(image)
                draw.text(
                    (30, 30),
                    f"HINT ALPHA SYNTHETIC / frame {self.frames}",
                    fill="white",
                )
                draw.rectangle(
                    (40 + self.frames % 400, 190, 120 + self.frames % 400, 310),
                    fill="#f8edcb",
                )
                self.frames += 1
                now = time.monotonic()
                self.accept(
                    (
                        "frame",
                        self.frames,
                        now,
                        time.time(),
                        image.size,
                        image.tobytes(),
                        (0, 0, 960, 540),
                    )
                )
            elif self.session:
                geometry(self.target[0], self.target[1])
                item = self.session.read()
                if item and item[0] == "error":
                    raise RuntimeError(item[1])
                if item:
                    self.accept(item)
                if not self.session.process.is_alive():
                    raise RuntimeError("采集进程退出")
        except Exception as exc:
            self._capture_error(exc)
        finally:
            self.after(100, self.tick)

    def close(self):
        self.demo = False
        self.stop_video_test()
        self.stop()
        self.destroy()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--demo", action="store_true", help="只运行合成画面，验证内测壳与证据记录"
    )
    parser.add_argument(
        "--experimental-runtime-advisory",
        action="store_true",
        help=(
            "内部开发验证：允许未正式promotion的Runtime Vision驱动只读向听显示；"
            "不会启用Executor"
        ),
    )
    args = parser.parse_args()
    dpi_awareness()
    HintAlphaApp(
        demo=args.demo,
        experimental_runtime_advisory=args.experimental_runtime_advisory,
    ).mainloop()


if __name__ == "__main__":
    main()
