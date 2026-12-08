# -*- coding: utf-8 -*-
"""
Windows 桌面窗口文件拖放管理模块（基于 Win32 WM_DROPFILES，无需第三方依赖）。
支持将单个或多个图片文件、文件夹（含中文路径）直接拖放到 Tkinter 窗口中。
在 WndProc 回调中仅读取路径并写入线程安全队列，由 Tkinter 主循环定时消费，避免在 DispatchMessageW 期间重入 Tcl/Tk 导致崩溃。
"""

import ctypes
from ctypes import wintypes
import queue
import sys
import tkinter as tk
from typing import Callable, List, Optional


WM_DROPFILES = 0x0233  # Win32 文件拖放消息标识
WM_COPYDATA = 0x004A  # Win32 数据复制消息标识（UIPI 放行用）
WM_COPYGLOBALDATA = 0x0049  # Win32 全局数据消息标识（UIPI 放行用）
WM_NCDESTROY = 0x0082  # Win32 窗口销毁通知消息标识
GWLP_WNDPROC = -4  # 设置/获取窗口过程指针的索引常量
MSGFLT_ALLOW = 1  # ChangeWindowMessageFilterEx 允许放行常量
QUERY_FILE_COUNT = 0xFFFFFFFF  # DragQueryFileW 查询文件数量的特殊索引
DROP_POLL_INTERVAL_MS = 50  # 主循环轮询拖放队列的时间间隔（毫秒）


def _is_64bit_python() -> bool:
    """
    判断当前运行环境是否为 64 位 Python
    """
    return ctypes.sizeof(ctypes.c_void_p) == 8


class Win32DropTargetManager:
    """
    Tkinter 窗口 Win32 原生文件拖放管理类
    """

    def __init__(self, root: tk.Tk, on_drop_files: Callable[[List[str]], None]) -> None:
        """
        初始化拖放管理器
        """
        self._root = root  # Tkinter 根窗口对象
        self._on_drop_files = on_drop_files  # 收到拖放文件路径列表后的回调函数
        self._hwnd: int = 0  # 注册拖放的顶层窗口句柄
        self._orig_wndproc: int = 0  # 原始窗口过程地址
        self._wndproc_ref: Optional[object] = None  # 新窗口过程回调强引用（防止被 GC 回收）
        self._installed: bool = False  # 拖放钩子是否已成功安装
        self._polling: bool = False  # 主循环拖放队列轮询是否已启动
        self._poll_after_id: Optional[str] = None  # Tk after 定时任务句柄
        self._drop_queue: queue.Queue = queue.Queue()  # WndProc 向 Tk 主循环安全传递拖放路径的队列
        self._user32 = None  # Win32 user32 动态库句柄
        self._shell32 = None  # Win32 shell32 动态库句柄
        self._set_window_long_ptr = None  # SetWindowLongPtrW / SetWindowLongW 函数引用

    @property
    def is_installed(self) -> bool:
        """
        返回当前窗口是否已成功启用拖放功能
        """
        return self._installed

    @property
    def target_hwnd(self) -> int:
        """
        返回当前已注册拖放的顶层窗口句柄
        """
        return self._hwnd

    def install(self) -> bool:
        """
        为 Tkinter 顶层窗口启用文件拖放并挂接 WM_DROPFILES 消息处理，返回是否成功
        """
        if self._installed:
            return True
        if sys.platform != "win32":
            return False

        self._root.update_idletasks()
        hwnd = self._resolve_toplevel_hwnd()
        if not hwnd:
            return False

        self._init_win32_apis()
        if self._user32 is None or self._shell32 is None or self._set_window_long_ptr is None:
            return False

        self._allow_uipi_drop_messages(hwnd)
        self._shell32.DragAcceptFiles(hwnd, True)

        long_ptr_t = ctypes.c_ssize_t
        wparam_t = ctypes.c_size_t
        lparam_t = ctypes.c_ssize_t
        wndproc_type = ctypes.WINFUNCTYPE(long_ptr_t, wintypes.HWND, wintypes.UINT, wparam_t, lparam_t)

        def _custom_wndproc(msg_hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_DROPFILES:
                paths = self._extract_dropped_paths(wparam)
                if paths:
                    self._drop_queue.put(paths)
                return 0
            if msg == WM_NCDESTROY:
                orig_proc = self._orig_wndproc
                self._restore_wndproc_only()
                if orig_proc:
                    return int(self._user32.CallWindowProcW(orig_proc, msg_hwnd, msg, wparam, lparam))
                return 0
            return int(self._user32.CallWindowProcW(self._orig_wndproc, msg_hwnd, msg, wparam, lparam))

        callback = wndproc_type(_custom_wndproc)
        proc_ptr = ctypes.cast(callback, ctypes.c_void_p).value
        if not proc_ptr:
            return False

        prev_proc = int(self._set_window_long_ptr(hwnd, GWLP_WNDPROC, proc_ptr))
        if not prev_proc:
            return False

        self._hwnd = hwnd
        self._orig_wndproc = prev_proc
        self._wndproc_ref = callback
        self._installed = True
        self._polling = True
        self._root.bind("<Destroy>", self._handle_root_destroy, add="+")
        self._schedule_drop_poll()
        return True

    def uninstall(self) -> None:
        """
        卸载窗口拖放钩子、停止轮询并恢复原始窗口过程
        """
        self._polling = False
        if self._poll_after_id is not None:
            try:
                self._root.after_cancel(self._poll_after_id)
            except Exception:
                pass
            self._poll_after_id = None
        self._restore_wndproc_only()

    def _restore_wndproc_only(self) -> None:
        """
        仅恢复 Win32 原始窗口过程与拖放状态（不调用任何 Tk 接口，供 WM_NCDESTROY 安全调用）
        """
        if not self._installed:
            return
        self._installed = False
        try:
            if self._hwnd and self._orig_wndproc and self._set_window_long_ptr is not None:
                self._set_window_long_ptr(self._hwnd, GWLP_WNDPROC, self._orig_wndproc)
            if self._hwnd and self._shell32 is not None:
                self._shell32.DragAcceptFiles(self._hwnd, False)
        except Exception:
            pass
        finally:
            self._orig_wndproc = 0

    def _schedule_drop_poll(self) -> None:
        """
        在 Tkinter 主循环中注册下一次拖放队列检查
        """
        if not self._polling:
            return
        try:
            self._poll_after_id = self._root.after(DROP_POLL_INTERVAL_MS, self._poll_drop_queue)
        except tk.TclError:
            self._polling = False
            self._poll_after_id = None

    def _poll_drop_queue(self) -> None:
        """
        主循环定时消费拖放队列中的文件路径并触发业务回调
        """
        self._poll_after_id = None
        if not self._polling:
            return

        batches: List[List[str]] = []
        while True:
            try:
                batches.append(self._drop_queue.get_nowait())
            except queue.Empty:
                break

        for paths in batches:
            self._on_drop_files(paths)

        self._schedule_drop_poll()

    def _handle_root_destroy(self, event: tk.Event) -> None:
        """
        响应根窗口销毁事件，确保停止轮询并卸载窗口过程钩子
        """
        if event.widget is self._root:
            self.uninstall()

    def _resolve_toplevel_hwnd(self) -> int:
        """
        解析 Tkinter 根窗口对应的 Win32 顶层框架句柄（保证拖放到窗口任意子控件区域均可响应）
        """
        try:
            frame_hex = self._root.wm_frame()
            if frame_hex:
                frame_hwnd = int(frame_hex, 16)
                if frame_hwnd:
                    return frame_hwnd
        except Exception:
            pass

        child_hwnd = int(self._root.winfo_id())
        if not child_hwnd:
            return 0
        user32 = ctypes.windll.user32
        user32.GetParent.argtypes = [wintypes.HWND]
        user32.GetParent.restype = wintypes.HWND
        parent_hwnd = user32.GetParent(child_hwnd)
        return int(parent_hwnd) if parent_hwnd else child_hwnd

    def _init_win32_apis(self) -> None:
        """
        初始化 Win32 API 函数签名（显式声明 64/32 位指针类型避免截断）
        """
        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32

        long_ptr_t = ctypes.c_ssize_t
        wparam_t = ctypes.c_size_t
        lparam_t = ctypes.c_ssize_t

        if _is_64bit_python():
            set_long = user32.SetWindowLongPtrW
        else:
            set_long = user32.SetWindowLongW
        set_long.argtypes = [wintypes.HWND, ctypes.c_int, long_ptr_t]
        set_long.restype = long_ptr_t

        user32.CallWindowProcW.argtypes = [long_ptr_t, wintypes.HWND, wintypes.UINT, wparam_t, lparam_t]
        user32.CallWindowProcW.restype = long_ptr_t

        shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
        shell32.DragAcceptFiles.restype = None

        shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
        shell32.DragQueryFileW.restype = wintypes.UINT

        shell32.DragFinish.argtypes = [wintypes.HANDLE]
        shell32.DragFinish.restype = None

        self._user32 = user32
        self._shell32 = shell32
        self._set_window_long_ptr = set_long

    def _allow_uipi_drop_messages(self, hwnd: int) -> None:
        """
        在管理员权限运行时尝试放行 UIPI 拖放消息，确保资源管理器仍可拖入文件
        """
        try:
            change_filter = self._user32.ChangeWindowMessageFilterEx
            change_filter.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.DWORD, ctypes.c_void_p]
            change_filter.restype = wintypes.BOOL
            for msg_id in (WM_DROPFILES, WM_COPYDATA, WM_COPYGLOBALDATA):
                change_filter(hwnd, msg_id, MSGFLT_ALLOW, None)
        except Exception:
            pass

    def _extract_dropped_paths(self, hdrop: int) -> List[str]:
        """
        从 Win32 HDROP 句柄读取全部拖放文件路径并释放句柄资源
        """
        paths: List[str] = []
        if not hdrop or self._shell32 is None:
            return paths

        try:
            file_count = int(self._shell32.DragQueryFileW(hdrop, QUERY_FILE_COUNT, None, 0))
            for idx in range(file_count):
                char_len = int(self._shell32.DragQueryFileW(hdrop, idx, None, 0))
                if char_len <= 0:
                    continue
                buf = ctypes.create_unicode_buffer(char_len + 1)
                self._shell32.DragQueryFileW(hdrop, idx, buf, char_len + 1)
                if buf.value:
                    paths.append(buf.value)
        finally:
            self._shell32.DragFinish(hdrop)

        return paths
