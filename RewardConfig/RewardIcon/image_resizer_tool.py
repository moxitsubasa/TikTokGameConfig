# -*- coding: utf-8 -*-
"""
图片分辨率自动调整图形化与命令行工具。
默认将目标目录（默认即工具所在目录）中的图片自动调整为 180x180 px，小了放大、大了缩小。
支持双击图形界面操作、拖拽图片或文件夹到程序上自动处理，以及命令行批处理调用。
"""

import argparse
from dataclasses import dataclass, field
import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk
from typing import Any, Callable, Dict, List, Optional, Tuple

from image_resizer_core import (
    ACTION_FAILED,
    ACTION_SKIPPED,
    DEFAULT_TARGET_HEIGHT,
    DEFAULT_TARGET_WIDTH,
    FORMAT_KEEP,
    FORMAT_PNG,
    ImageFileInfo,
    ImageResizeManager,
    MODE_CONTAIN,
    MODE_COVER,
    MODE_STRETCH,
    ResizeBatchSummaryInfo,
    ResizeItemResultInfo,
    ResizeOptionInfo,
)
from win32_drop_manager import Win32DropTargetManager


SCALE_MODE_LABELS: Dict[str, str] = {
    MODE_CONTAIN: "等比居中补透明边（推荐，不变形）",
    MODE_STRETCH: "直接拉伸至目标尺寸",
    MODE_COVER: "等比居中裁剪填充",
}  # 缩放模式代码到中文展示名的映射

LABEL_TO_SCALE_MODE: Dict[str, str] = {v: k for k, v in SCALE_MODE_LABELS.items()}  # 中文展示名到缩放模式代码的映射

FORMAT_LABELS: Dict[str, str] = {
    FORMAT_PNG: "统一转为 PNG（默认）",
    FORMAT_KEEP: "保持原格式",
}  # 输出格式策略代码到中文展示名的映射

LABEL_TO_FORMAT: Dict[str, str] = {v: k for k, v in FORMAT_LABELS.items()}  # 中文展示名到输出格式策略代码的映射

SIZE_PRESETS = (
    ("180×180 (默认)", 180, 180),
    ("512×512", 512, 512),
    ("256×256", 256, 256),
    ("128×128", 128, 128),
)  # 常用目标分辨率快捷预设列表


def get_app_dir() -> str:
    """
    获取工具所在目录（兼容 PyInstaller 单文件打包后的 exe 路径）
    """
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


@dataclass
class ToolUiStateInfo:
    """
    图形界面运行状态信息类
    """

    target_dir: str  # 当前选中的扫描目录
    selected_files: List[str] = field(default_factory=list)  # 手动选择或拖入的图片路径列表（为空时按目录扫描）
    is_running: bool = False  # 当前是否正在执行批量处理任务


class ImageResizerView(ttk.Frame):
    """
    图片分辨率工具主界面表现类（仅负责界面布局、表单数据读写、列表和日志渲染）
    """

    def __init__(
        self,
        parent: tk.Widget,
        default_dir: str,
        on_browse_dir: Callable[[], None],
        on_select_files: Callable[[], None],
        on_use_current_dir: Callable[[], None],
        on_refresh: Callable[[], None],
        on_start_resize: Callable[[], None],
        on_clear_log: Callable[[], None],
        on_option_changed: Callable[[], None],
    ) -> None:
        """
        初始化主界面表现组件并绑定交互回调
        """
        super().__init__(parent, padding=10)
        self._on_browse_dir = on_browse_dir  # 选择目录回调
        self._on_select_files = on_select_files  # 选择图片文件回调
        self._on_use_current_dir = on_use_current_dir  # 重置回工具所在目录回调
        self._on_refresh = on_refresh  # 刷新列表回调
        self._on_start_resize = on_start_resize  # 开始批量调整回调
        self._on_clear_log = on_clear_log  # 清空日志回调
        self._on_option_changed = on_option_changed  # 参数变更刷新预估回调

        self.source_label_var = tk.StringVar(value=default_dir)  # 当前目标路径展示变量
        self.width_var = tk.StringVar(value=str(DEFAULT_TARGET_WIDTH))  # 目标宽度输入变量
        self.height_var = tk.StringVar(value=str(DEFAULT_TARGET_HEIGHT))  # 目标高度输入变量
        self.mode_var = tk.StringVar(value=SCALE_MODE_LABELS[MODE_CONTAIN])  # 缩放模式下拉框变量
        self.format_var = tk.StringVar(value=FORMAT_LABELS[FORMAT_PNG])  # 输出格式下拉框变量（默认转为 PNG）
        self.overwrite_var = tk.BooleanVar(value=True)  # 是否覆盖原图开关变量
        self.output_dir_var = tk.StringVar(value="resized")  # 非覆盖模式输出子目录变量
        self.recursive_var = tk.BooleanVar(value=False)  # 是否扫描子目录开关变量
        self.skip_matched_var = tk.BooleanVar(value=True)  # 尺寸已匹配时是否跳过开关变量
        self.auto_resize_on_drop_var = tk.BooleanVar(value=True)  # 拖入图片后是否自动执行调整开关变量
        self.drop_hint_var = tk.StringVar(value="可将单张/多张图片或文件夹直接拖动放置到窗口任意位置")  # 拖放提示区文本变量
        self.status_var = tk.StringVar(value="就绪：默认将图片调整为 180×180 px（小图放大、大图缩小，支持拖放图片）")  # 底部状态栏文本变量
        self.progress_var = tk.DoubleVar(value=0.0)  # 进度条百分比变量

        self._interactive_widgets: List[tk.Widget] = []  # 执行期间需要禁用的交互控件列表
        self._output_dir_entry: Optional[ttk.Entry] = None  # 输出子目录输入框引用
        self._file_tree: Optional[ttk.Treeview] = None  # 待处理图片预览表格引用
        self._log_text: Optional[scrolledtext.ScrolledText] = None  # 运行日志文本框引用

        self._build_ui()

    def _build_ui(self) -> None:
        """
        构建主窗口各功能区块布局
        """
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=3)
        self.rowconfigure(4, weight=2)

        self._build_source_section()
        self._build_options_section()
        self._build_file_table_section()
        self._build_action_section()
        self._build_log_section()
        self._update_output_dir_entry_state()

    def _build_source_section(self) -> None:
        """
        构建待处理图片目录与文件来源选择区（含拖放提示区）
        """
        frame = ttk.LabelFrame(self, text="1. 图片来源（默认扫描工具目录，支持直接拖动图片/文件夹放置到窗口）", padding=8)
        frame.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        frame.columnconfigure(1, weight=1)

        ttk.Label(frame, text="当前目标：").grid(row=0, column=0, sticky="w", padx=(0, 6))
        path_entry = ttk.Entry(frame, textvariable=self.source_label_var, state="readonly")
        path_entry.grid(row=0, column=1, sticky="ew", padx=(0, 8))

        btn_frame = ttk.Frame(frame)
        btn_frame.grid(row=0, column=2, sticky="e")

        btn_dir = ttk.Button(btn_frame, text="选择目录", command=self._on_browse_dir)
        btn_dir.pack(side="left", padx=(0, 4))
        btn_files = ttk.Button(btn_frame, text="选择图片", command=self._on_select_files)
        btn_files.pack(side="left", padx=(0, 4))
        btn_reset = ttk.Button(btn_frame, text="工具目录", command=self._on_use_current_dir)
        btn_reset.pack(side="left", padx=(0, 4))
        btn_refresh = ttk.Button(btn_frame, text="刷新列表", command=self._on_refresh)
        btn_refresh.pack(side="left")

        drop_bar = tk.Frame(frame, bg="#eef5ff", highlightbackground="#7aa7e0", highlightthickness=1)
        drop_bar.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        drop_bar.columnconfigure(0, weight=1)

        drop_label = tk.Label(
            drop_bar,
            textvariable=self.drop_hint_var,
            bg="#eef5ff",
            fg="#1f4e8c",
            anchor="w",
            padx=10,
            pady=8,
        )
        drop_label.grid(row=0, column=0, sticky="ew")

        chk_auto_drop = tk.Checkbutton(
            drop_bar,
            text="拖入后自动调整",
            variable=self.auto_resize_on_drop_var,
            bg="#eef5ff",
            activebackground="#eef5ff",
            fg="#1f4e8c",
            selectcolor="#ffffff",
            padx=8,
        )
        chk_auto_drop.grid(row=0, column=1, sticky="e", padx=(0, 6))

        self._interactive_widgets.extend([btn_dir, btn_files, btn_reset, btn_refresh, chk_auto_drop])

    def _build_options_section(self) -> None:
        """
        构建分辨率目标尺寸、缩放模式与输出选项配置区
        """
        frame = ttk.LabelFrame(self, text="2. 分辨率与输出设置（默认 180×180 px、转为 PNG，小了放大、大了缩小）", padding=8)
        frame.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        frame.columnconfigure(5, weight=1)

        ttk.Label(frame, text="目标宽度(px)：").grid(row=0, column=0, sticky="w")
        width_entry = ttk.Entry(frame, textvariable=self.width_var, width=8)
        width_entry.grid(row=0, column=1, sticky="w", padx=(4, 12))
        width_entry.bind("<FocusOut>", lambda _e: self._on_option_changed())

        ttk.Label(frame, text="目标高度(px)：").grid(row=0, column=2, sticky="w")
        height_entry = ttk.Entry(frame, textvariable=self.height_var, width=8)
        height_entry.grid(row=0, column=3, sticky="w", padx=(4, 12))
        height_entry.bind("<FocusOut>", lambda _e: self._on_option_changed())

        preset_frame = ttk.Frame(frame)
        preset_frame.grid(row=0, column=4, columnspan=2, sticky="w")
        ttk.Label(preset_frame, text="快捷尺寸：").pack(side="left", padx=(0, 4))
        for label, w_val, h_val in SIZE_PRESETS:
            preset_btn = ttk.Button(
                preset_frame,
                text=label,
                command=lambda w=w_val, h=h_val: self._apply_preset(w, h),
            )
            preset_btn.pack(side="left", padx=(0, 4))
            self._interactive_widgets.append(preset_btn)

        ttk.Label(frame, text="缩放方式：").grid(row=1, column=0, sticky="w", pady=(8, 0))
        mode_combo = ttk.Combobox(
            frame,
            textvariable=self.mode_var,
            values=list(SCALE_MODE_LABELS.values()),
            state="readonly",
            width=30,
        )
        mode_combo.grid(row=1, column=1, columnspan=2, sticky="w", padx=(4, 12), pady=(8, 0))
        mode_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_option_changed())

        ttk.Label(frame, text="输出格式：").grid(row=1, column=3, sticky="w", pady=(8, 0))
        format_combo = ttk.Combobox(
            frame,
            textvariable=self.format_var,
            values=list(FORMAT_LABELS.values()),
            state="readonly",
            width=16,
        )
        format_combo.grid(row=1, column=4, sticky="w", padx=(4, 12), pady=(8, 0))
        format_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_option_changed())

        flags_frame = ttk.Frame(frame)
        flags_frame.grid(row=2, column=0, columnspan=6, sticky="ew", pady=(8, 0))

        chk_overwrite = ttk.Checkbutton(
            flags_frame,
            text="覆盖原图",
            variable=self.overwrite_var,
            command=self._handle_overwrite_toggle,
        )
        chk_overwrite.pack(side="left", padx=(0, 10))

        ttk.Label(flags_frame, text="输出子目录：").pack(side="left")
        out_entry = ttk.Entry(flags_frame, textvariable=self.output_dir_var, width=16)
        out_entry.pack(side="left", padx=(4, 14))
        self._output_dir_entry = out_entry

        chk_recursive = ttk.Checkbutton(
            flags_frame,
            text="包含子目录",
            variable=self.recursive_var,
            command=self._on_refresh,
        )
        chk_recursive.pack(side="left", padx=(0, 14))

        chk_skip = ttk.Checkbutton(
            flags_frame,
            text="已是目标尺寸时跳过",
            variable=self.skip_matched_var,
        )
        chk_skip.pack(side="left")

        self._interactive_widgets.extend([
            width_entry,
            height_entry,
            mode_combo,
            format_combo,
            chk_overwrite,
            out_entry,
            chk_recursive,
            chk_skip,
        ])

    def _build_file_table_section(self) -> None:
        """
        构建待处理图片清单预览表格区
        """
        frame = ttk.LabelFrame(self, text="3. 待处理图片列表", padding=8)
        frame.grid(row=2, column=0, sticky="nsew", pady=(0, 8))
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)

        columns = ("name", "size", "format", "action")
        tree = ttk.Treeview(frame, columns=columns, show="headings", height=8)
        tree.heading("name", text="文件名")
        tree.heading("size", text="当前分辨率")
        tree.heading("format", text="原格式")
        tree.heading("action", text="预计处理")

        tree.column("name", width=360, anchor="w")
        tree.column("size", width=130, anchor="center")
        tree.column("format", width=90, anchor="center")
        tree.column("action", width=130, anchor="center")

        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)

        tree.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        self._file_tree = tree

    def _build_action_section(self) -> None:
        """
        构建主执行按钮与进度条控制区
        """
        frame = ttk.Frame(self)
        frame.grid(row=3, column=0, sticky="ew", pady=(0, 8))
        frame.columnconfigure(1, weight=1)

        start_btn = ttk.Button(frame, text="一键自动调整分辨率", command=self._on_start_resize)
        start_btn.grid(row=0, column=0, padx=(0, 10))

        progress = ttk.Progressbar(frame, variable=self.progress_var, maximum=100.0)
        progress.grid(row=0, column=1, sticky="ew", padx=(0, 10))

        clear_btn = ttk.Button(frame, text="清空日志", command=self._on_clear_log)
        clear_btn.grid(row=0, column=2)

        status_label = ttk.Label(frame, textvariable=self.status_var)
        status_label.grid(row=1, column=0, columnspan=3, sticky="w", pady=(6, 0))

        self._interactive_widgets.extend([start_btn, clear_btn])

    def _build_log_section(self) -> None:
        """
        构建执行日志展示区
        """
        frame = ttk.LabelFrame(self, text="4. 处理日志", padding=6)
        frame.grid(row=4, column=0, sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)

        log_widget = scrolledtext.ScrolledText(frame, height=8, state="disabled", wrap="word")
        log_widget.grid(row=0, column=0, sticky="nsew")
        self._log_text = log_widget

    def _apply_preset(self, width: int, height: int) -> None:
        """
        应用预设的目标宽高并通知刷新列表预估
        """
        self.width_var.set(str(width))
        self.height_var.set(str(height))
        self._on_option_changed()

    def _handle_overwrite_toggle(self) -> None:
        """
        响应覆盖原图勾选切换，更新输出子目录输入框可用状态
        """
        self._update_output_dir_entry_state()
        self._on_option_changed()

    def _update_output_dir_entry_state(self) -> None:
        """
        根据覆盖模式控制输出子目录输入框状态
        """
        if self._output_dir_entry is None:
            return
        state = "disabled" if self.overwrite_var.get() else "normal"
        self._output_dir_entry.configure(state=state)

    def read_options(self) -> Optional[ResizeOptionInfo]:
        """
        从界面控件读取并解析调整参数，数值非法时返回 None 并提示
        """
        try:
            width = int(self.width_var.get().strip())
            height = int(self.height_var.get().strip())
        except ValueError:
            messagebox.showwarning("参数错误", "目标宽度和高度必须填写正整数（例如 180）。")
            return None

        return ResizeOptionInfo(
            target_width=width,
            target_height=height,
            scale_mode=LABEL_TO_SCALE_MODE.get(self.mode_var.get(), MODE_CONTAIN),
            output_format=LABEL_TO_FORMAT.get(self.format_var.get(), FORMAT_PNG),
            overwrite=bool(self.overwrite_var.get()),
            output_dir_name=self.output_dir_var.get().strip() or "resized",
            recursive=bool(self.recursive_var.get()),
            skip_matched=bool(self.skip_matched_var.get()),
        )

    def read_options_silent(self) -> ResizeOptionInfo:
        """
        静默读取界面参数（解析失败时回退到默认 180×180，供列表预估使用）
        """
        try:
            width = int(self.width_var.get().strip())
            height = int(self.height_var.get().strip())
            if width <= 0 or height <= 0:
                raise ValueError("non-positive")
        except ValueError:
            width = DEFAULT_TARGET_WIDTH
            height = DEFAULT_TARGET_HEIGHT

        return ResizeOptionInfo(
            target_width=width,
            target_height=height,
            scale_mode=LABEL_TO_SCALE_MODE.get(self.mode_var.get(), MODE_CONTAIN),
            output_format=LABEL_TO_FORMAT.get(self.format_var.get(), FORMAT_PNG),
            overwrite=bool(self.overwrite_var.get()),
            output_dir_name=self.output_dir_var.get().strip() or "resized",
            recursive=bool(self.recursive_var.get()),
            skip_matched=bool(self.skip_matched_var.get()),
        )

    def set_source_display(self, text: str) -> None:
        """
        更新界面顶部当前图片来源路径展示文案
        """
        self.source_label_var.set(text)

    def set_drop_hint(self, text: str) -> None:
        """
        更新拖放提示区的状态文案
        """
        self.drop_hint_var.set(text)

    def is_auto_resize_on_drop(self) -> bool:
        """
        返回是否开启拖入图片后立即自动调整分辨率
        """
        return bool(self.auto_resize_on_drop_var.get())

    def render_file_list(self, items: List[ImageFileInfo]) -> None:
        """
        刷新待处理图片预览表格内容
        """
        if self._file_tree is None:
            return
        for row_id in self._file_tree.get_children():
            self._file_tree.delete(row_id)

        for info in items:
            size_text = f"{info.width}×{info.height}" if info.width > 0 and info.height > 0 else "读取失败"
            fmt_text = info.image_format or "-"
            self._file_tree.insert("", "end", values=(info.file_name, size_text, fmt_text, info.planned_action))

    def set_busy(self, busy: bool) -> None:
        """
        切换界面忙碌状态，避免批量处理期间重复点击
        """
        target_state = "disabled" if busy else "normal"
        for widget in self._interactive_widgets:
            if isinstance(widget, ttk.Combobox):
                widget.configure(state="disabled" if busy else "readonly")
            else:
                widget.configure(state=target_state)
        if not busy:
            self._update_output_dir_entry_state()

    def set_progress(self, percent: float, status_text: str) -> None:
        """
        更新进度条百分比与状态栏说明文字
        """
        self.progress_var.set(max(0.0, min(100.0, percent)))
        self.status_var.set(status_text)

    def append_log(self, message: str) -> None:
        """
        向日志窗口追加一条带时间戳的记录
        """
        if self._log_text is None:
            return
        timestamp = time.strftime("%H:%M:%S")
        self._log_text.configure(state="normal")
        self._log_text.insert("end", f"[{timestamp}] {message}\n")
        self._log_text.see("end")
        self._log_text.configure(state="disabled")

    def clear_log(self) -> None:
        """
        清空日志窗口内容
        """
        if self._log_text is None:
            return
        self._log_text.configure(state="normal")
        self._log_text.delete("1.0", "end")
        self._log_text.configure(state="disabled")


class ImageResizerAppManager:
    """
    图形界面应用协调管理类（负责驱动核心缩放管理器与界面表现层协作）
    """

    def __init__(
        self,
        root: tk.Tk,
        initial_dir: str,
        initial_paths: Optional[List[str]] = None,
        auto_run_on_start: bool = False,
    ) -> None:
        """
        初始化图形界面应用管理器
        """
        self._root = root  # Tkinter 根窗口对象
        self._resize_manager = ImageResizeManager()  # 核心图片缩放管理器
        self._state = ToolUiStateInfo(target_dir=os.path.abspath(initial_dir))  # 界面运行状态信息
        self._current_file_paths: List[str] = []  # 当前扫描/选中的待处理图片路径列表
        self._worker_queue: queue.Queue = queue.Queue()  # 后台线程向主线程回传进度的安全队列

        self._root.title("图片分辨率自动调整工具（默认 180×180 px，支持拖放）")
        self._root.geometry("840x680")
        self._root.minsize(760, 590)

        self._view = ImageResizerView(
            parent=self._root,
            default_dir=self._state.target_dir,
            on_browse_dir=self._handle_browse_dir,
            on_select_files=self._handle_select_files,
            on_use_current_dir=self._handle_use_app_dir,
            on_refresh=self.refresh_file_list,
            on_start_resize=self.start_batch_resize,
            on_clear_log=self._handle_clear_log,
            on_option_changed=self.refresh_file_list,
        )
        self._view.pack(fill="both", expand=True)

        self._drop_manager = Win32DropTargetManager(
            root=self._root,
            on_drop_files=self._handle_dropped_paths,
        )  # Windows 窗口拖放管理器
        self._install_drop_target()

        if initial_paths:
            self._apply_initial_paths(initial_paths)
        else:
            self.refresh_file_list()

        if auto_run_on_start and self._current_file_paths:
            self._root.after(150, lambda: self.start_batch_resize(show_success_dialog=False))

    def _install_drop_target(self) -> None:
        """
        在主窗口安装 Windows 原生拖放钩子并更新界面提示
        """
        installed = self._drop_manager.install()
        if installed:
            self._view.set_drop_hint("支持拖动放置：将单张/多张图片或文件夹直接拖到此窗口任意位置")
        else:
            self._view.set_drop_hint("当前系统环境未启用窗口拖放，请使用上方“选择目录”或“选择图片”按钮")

    def _handle_dropped_paths(self, raw_paths: List[str]) -> None:
        """
        响应拖放到窗口中的图片或文件夹路径
        """
        if self._state.is_running:
            self._view.append_log("当前正在执行批量处理，请完成后再拖入新的图片。")
            return

        abs_paths = [os.path.abspath(p) for p in raw_paths if p and os.path.exists(p)]
        if not abs_paths:
            return

        options = self._view.read_options_silent()
        exclude_name = "" if options.overwrite else options.output_dir_name
        auto_run = self._view.is_auto_resize_on_drop()

        if len(abs_paths) == 1 and os.path.isdir(abs_paths[0]):
            collected = self._resize_manager.scan_directory(
                abs_paths[0],
                recursive=options.recursive,
                exclude_dir_name=exclude_name,
            )
            if not collected:
                self._view.set_drop_hint(f"拖入目录中未找到受支持的图片：{os.path.basename(abs_paths[0])}")
                self._view.append_log(f"拖入目录无受支持图片：{abs_paths[0]}")
                return
            self._state.target_dir = abs_paths[0]
            self._state.selected_files = []
            self._view.set_source_display(self._state.target_dir)
            self._view.set_drop_hint(f"已拖入目录：{os.path.basename(abs_paths[0])}（共 {len(collected)} 张图片）")
            self._view.append_log(f"已拖入目录：{abs_paths[0]}（共 {len(collected)} 张图片）")
        else:
            collected = self._resize_manager.collect_input_files(
                abs_paths,
                recursive=options.recursive,
                exclude_dir_name=exclude_name,
            )
            if not collected:
                self._view.set_drop_hint("拖入内容中未找到受支持的图片（支持 PNG/JPG/WEBP/BMP/TIFF/GIF）")
                self._view.append_log("忽略拖入内容：未检测到受支持的图片文件。")
                return

            if auto_run or not self._state.selected_files:
                self._state.selected_files = collected
            else:
                merged = list(self._state.selected_files)
                seen = {os.path.normcase(p) for p in merged}
                for item in collected:
                    key = os.path.normcase(item)
                    if key not in seen:
                        seen.add(key)
                        merged.append(item)
                self._state.selected_files = merged

            self._view.set_source_display(f"已拖入 {len(self._state.selected_files)} 张图片")
            self._view.set_drop_hint(f"已接收拖入 {len(collected)} 张图片（当前列表共 {len(self._state.selected_files)} 张）")
            self._view.append_log(f"已接收拖入 {len(collected)} 张图片")

        self.refresh_file_list()
        if auto_run and self._current_file_paths:
            self.start_batch_resize(show_success_dialog=False)

    def _apply_initial_paths(self, raw_paths: List[str]) -> None:
        """
        加载通过拖拽或启动参数传入的文件或目录路径
        """
        abs_paths = [os.path.abspath(p) for p in raw_paths if p and os.path.exists(p)]
        if len(abs_paths) == 1 and os.path.isdir(abs_paths[0]):
            self._state.target_dir = abs_paths[0]
            self._state.selected_files = []
            self._view.set_source_display(self._state.target_dir)
        else:
            options = self._view.read_options_silent()
            exclude_name = "" if options.overwrite else options.output_dir_name
            collected = self._resize_manager.collect_input_files(
                abs_paths,
                recursive=options.recursive,
                exclude_dir_name=exclude_name,
            )
            self._state.selected_files = collected
            self._view.set_source_display(f"已拖入/选择 {len(collected)} 张图片")
        self.refresh_file_list()

    def _handle_browse_dir(self) -> None:
        """
        打开文件夹选择对话框并切换到所选目录
        """
        chosen = filedialog.askdirectory(initialdir=self._state.target_dir, title="选择包含图片的目录")
        if not chosen:
            return
        self._state.target_dir = os.path.abspath(chosen)
        self._state.selected_files = []
        self._view.set_source_display(self._state.target_dir)
        self.refresh_file_list()

    def _handle_select_files(self) -> None:
        """
        打开多选图片对话框并加载所选文件
        """
        filetypes = [
            ("图片文件", "*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff *.gif"),
            ("所有文件", "*.*"),
        ]
        chosen_files = filedialog.askopenfilenames(
            initialdir=self._state.target_dir,
            title="选择需要调整分辨率的图片",
            filetypes=filetypes,
        )
        if not chosen_files:
            return
        self._state.selected_files = [os.path.abspath(p) for p in chosen_files]
        self._view.set_source_display(f"已手动选择 {len(self._state.selected_files)} 张图片")
        self.refresh_file_list()

    def _handle_use_app_dir(self) -> None:
        """
        快速切换回工具所在目录
        """
        self._state.target_dir = get_app_dir()
        self._state.selected_files = []
        self._view.set_source_display(self._state.target_dir)
        self.refresh_file_list()

    def _handle_clear_log(self) -> None:
        """
        清空界面日志区
        """
        self._view.clear_log()

    def refresh_file_list(self) -> None:
        """
        重新扫描当前图片来源并刷新预览表格
        """
        options = self._view.read_options_silent()
        if self._state.selected_files:
            file_paths = [p for p in self._state.selected_files if self._resize_manager.is_supported_image(p)]
        else:
            exclude_name = "" if options.overwrite else options.output_dir_name
            file_paths = self._resize_manager.scan_directory(
                self._state.target_dir,
                recursive=options.recursive,
                exclude_dir_name=exclude_name,
            )

        self._current_file_paths = file_paths
        inspected_items = [self._resize_manager.inspect_image(path, options) for path in file_paths]
        self._view.render_file_list(inspected_items)
        self._view.set_progress(
            0.0,
            f"共发现 {len(inspected_items)} 张图片，目标分辨率 {options.target_width}×{options.target_height} px",
        )

    def start_batch_resize(self, show_success_dialog: bool = True) -> None:
        """
        校验参数并在后台线程启动批量分辨率调整
        """
        if self._state.is_running:
            return

        options = self._view.read_options()
        if options is None:
            return

        validation_err = self._resize_manager.validate_options(options)
        if validation_err:
            messagebox.showwarning("参数错误", validation_err)
            return

        self.refresh_file_list()
        if not self._current_file_paths:
            messagebox.showinfo("提示", "当前目录或选择列表中没有可处理的图片文件。")
            return

        self._state.is_running = True
        self._view.set_busy(True)
        self._view.set_progress(0.0, f"开始处理 {len(self._current_file_paths)} 张图片...")
        self._view.append_log(
            f"开始批量调整：共 {len(self._current_file_paths)} 张，目标 {options.target_width}×{options.target_height} px，"
            f"模式={SCALE_MODE_LABELS.get(options.scale_mode, options.scale_mode)}，"
            f"覆盖原图={'是' if options.overwrite else '否(' + options.output_dir_name + ')'}"
        )

        files_snapshot = list(self._current_file_paths)
        while not self._worker_queue.empty():
            try:
                self._worker_queue.get_nowait()
            except queue.Empty:
                break

        worker = threading.Thread(
            target=self._run_worker,
            args=(files_snapshot, options, show_success_dialog),
            daemon=True,
        )
        worker.start()
        self._root.after(40, self._poll_worker_queue)

    def _run_worker(
        self,
        file_paths: List[str],
        options: ResizeOptionInfo,
        show_success_dialog: bool,
    ) -> None:
        """
        后台工作线程：逐张执行缩放并将事件写入线程安全队列
        """
        def on_progress(done_count: int, total_count: int, item_result: ResizeItemResultInfo) -> None:
            percent = (done_count / total_count * 100.0) if total_count > 0 else 100.0
            self._worker_queue.put(("progress", done_count, total_count, percent, item_result))

        summary = self._resize_manager.resize_batch(file_paths, options, on_progress=on_progress)
        self._worker_queue.put(("finished", summary, show_success_dialog))

    def _poll_worker_queue(self) -> None:
        """
        主线程定时轮询工作线程队列并刷新界面状态（避免子线程直接调用 Tkinter）
        """
        finished_payload: Optional[Tuple[ResizeBatchSummaryInfo, bool]] = None
        while True:
            try:
                event: Tuple[Any, ...] = self._worker_queue.get_nowait()
            except queue.Empty:
                break

            kind = event[0]
            if kind == "progress":
                self._on_item_finished(event[1], event[2], event[3], event[4])
            elif kind == "finished":
                finished_payload = (event[1], event[2])

        if finished_payload is not None:
            self._on_batch_finished(finished_payload[0], finished_payload[1])
        elif self._state.is_running:
            self._root.after(40, self._poll_worker_queue)

    def _on_item_finished(
        self,
        done_count: int,
        total_count: int,
        percent: float,
        result: ResizeItemResultInfo,
    ) -> None:
        """
        主线程回调：展示单张图片的处理进度与日志
        """
        file_name = os.path.basename(result.source_path)
        prefix = "[失败]" if result.action == ACTION_FAILED else ("[跳过]" if result.action == ACTION_SKIPPED else "[完成]")
        self._view.append_log(f"{prefix} {file_name} -> {result.message}")
        self._view.set_progress(percent, f"处理中：{done_count}/{total_count} - {file_name}")

    def _on_batch_finished(self, summary: ResizeBatchSummaryInfo, show_success_dialog: bool = True) -> None:
        """
        主线程回调：汇总批量处理结果并刷新列表
        """
        self._state.is_running = False
        self._view.set_busy(False)
        self.refresh_file_list()

        summary_text = (
            f"处理完成：共 {summary.total_count} 张 | "
            f"放大 {summary.upscaled_count} | "
            f"缩小 {summary.downscaled_count} | "
            f"其他调整 {summary.resized_count} | "
            f"跳过 {summary.skipped_count} | "
            f"失败 {summary.failed_count}"
        )
        self._view.append_log(summary_text)
        self._view.set_progress(100.0, summary_text)

        if summary.failed_count > 0:
            messagebox.showwarning("处理完成（部分失败）", summary_text)
        elif show_success_dialog:
            messagebox.showinfo("处理完成", summary_text)


def build_argument_parser() -> argparse.ArgumentParser:
    """
    构建命令行参数解析器
    """
    parser = argparse.ArgumentParser(
        description="自动设置图片分辨率工具（默认 180×180 px，小图放大、大图缩小）。",
    )
    parser.add_argument("paths", nargs="*", help="待处理的图片文件或目录路径（省略时默认使用工具所在目录）")
    parser.add_argument("--cli", action="store_true", help="强制使用命令行无界面模式运行")
    parser.add_argument("--width", type=int, default=None, help=f"目标宽度（像素），默认 {DEFAULT_TARGET_WIDTH}")
    parser.add_argument("--height", type=int, default=None, help=f"目标高度（像素），默认 {DEFAULT_TARGET_HEIGHT}")
    parser.add_argument(
        "--mode",
        choices=[MODE_CONTAIN, MODE_STRETCH, MODE_COVER],
        default=None,
        help="缩放模式：contain(等比居中补透明边，默认) / stretch(直接拉伸) / cover(等比居中裁剪)",
    )
    parser.add_argument(
        "--format",
        dest="output_format",
        choices=[FORMAT_PNG, FORMAT_KEEP],
        default=None,
        help="输出格式：png(统一转为PNG，默认) / keep(保持原格式)",
    )
    parser.add_argument("--out", default=None, help="非覆盖模式下的输出目录路径或子目录名（指定后不覆盖原图）")
    parser.add_argument("--recursive", action="store_true", help="扫描目录时递归包含子目录")
    parser.add_argument("--no-skip", action="store_true", help="即使尺寸和格式已匹配仍重新保存")
    return parser


def _safe_print(text: str, is_error: bool = False) -> None:
    """
    安全输出日志到标准输出或标准错误（兼容无控制台窗口模式）
    """
    stream = sys.stderr if is_error else sys.stdout
    if stream is not None:
        print(text, file=stream)


def run_cli_mode(args: argparse.Namespace) -> int:
    """
    执行命令行无界面批量调整模式，返回进程退出码
    """
    options = ResizeOptionInfo(
        target_width=args.width if args.width is not None else DEFAULT_TARGET_WIDTH,
        target_height=args.height if args.height is not None else DEFAULT_TARGET_HEIGHT,
        scale_mode=args.mode if args.mode is not None else MODE_CONTAIN,
        output_format=args.output_format if args.output_format is not None else FORMAT_PNG,
        overwrite=(args.out is None),
        output_dir_name=args.out if args.out is not None else "resized",
        recursive=bool(args.recursive),
        skip_matched=not bool(args.no_skip),
    )

    manager = ImageResizeManager()
    validation_err = manager.validate_options(options)
    if validation_err:
        _safe_print(f"[错误] {validation_err}", is_error=True)
        return 1

    input_paths = list(args.paths) if args.paths else [get_app_dir()]
    exclude_name = "" if options.overwrite else options.output_dir_name
    file_paths = manager.collect_input_files(
        input_paths,
        recursive=options.recursive,
        exclude_dir_name=exclude_name,
    )

    if not file_paths:
        _safe_print("未找到需要处理的图片文件。")
        return 0

    def on_progress(idx: int, total: int, result: ResizeItemResultInfo) -> None:
        _safe_print(f"[{idx}/{total}] {os.path.basename(result.source_path)} -> {result.message}")

    summary = manager.resize_batch(file_paths, options, on_progress=on_progress)
    _safe_print(
        f"处理完成：共 {summary.total_count} 张 | "
        f"放大 {summary.upscaled_count} | "
        f"缩小 {summary.downscaled_count} | "
        f"其他调整 {summary.resized_count} | "
        f"跳过 {summary.skipped_count} | "
        f"失败 {summary.failed_count}"
    )
    return 1 if summary.failed_count > 0 else 0


def main() -> int:
    """
    程序主入口：根据参数自动分发至命令行模式或图形界面模式
    """
    parser = build_argument_parser()
    args = parser.parse_args()

    explicit_cli = any([
        args.cli,
        args.width is not None,
        args.height is not None,
        args.mode is not None,
        args.output_format is not None,
        args.out is not None,
        args.recursive,
        args.no_skip,
    ])

    if explicit_cli:
        return run_cli_mode(args)

    root = tk.Tk()
    app_dir = get_app_dir()
    ImageResizerAppManager(
        root=root,
        initial_dir=app_dir,
        initial_paths=args.paths if args.paths else None,
        auto_run_on_start=bool(args.paths),
    )
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
