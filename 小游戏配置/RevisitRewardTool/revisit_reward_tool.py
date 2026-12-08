# -*- coding: utf-8 -*-
"""
TikTok 小游戏复访奖励（侧边栏 + 添加桌面）外部图形化配置工具。
脱离 Unity 游戏工程运行，不会将 client_secret 打入任何游戏包。
"""

import json
import os
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk
from typing import Callable, Dict, List, Optional

from revisit_reward_api import (
    GameProfileInfo,
    RevisitRewardManager,
    RewardConfigInfo,
    SCENE_ADD_TO_DESKTOP,
    SCENE_REVISIT_EDUCATION,
    STATUS_DISABLED,
    STATUS_ENABLED,
    STATUS_PREVIEW,
    VALID_STATUSES,
)


def get_app_dir() -> str:
    """
    获取应用运行目录（兼容 PyInstaller 单文件打包后的 exe 所在目录）
    """
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def get_profiles_file_path() -> str:
    """
    获取本地游戏档案存储路径（固定存放在工具所在目录下的 Config 文件夹）
    """
    return os.path.join(get_app_dir(), "Config", "profiles.local.json")


PROFILES_FILE = get_profiles_file_path()  # 本地游戏档案存储路径（Config/profiles.local.json）


class ProfileStoreManager:
    """
    本地游戏配置档案持久化管理类
    """

    def __init__(self, file_path: str = PROFILES_FILE) -> None:
        """
        初始化档案存储管理器
        """
        self.file_path = file_path  # 本地配置文件路径

    def load_all(self) -> Dict[str, GameProfileInfo]:
        """
        读取本地保存的全部游戏档案
        """
        if not os.path.exists(self.file_path):
            return {}
        try:
            with open(self.file_path, "r", encoding="utf-8") as fp:
                raw = json.load(fp)
        except Exception:
            return {}

        profiles: Dict[str, GameProfileInfo] = {}
        if isinstance(raw, dict):
            for name, item in raw.items():
                if not isinstance(item, dict):
                    continue
                profiles[name] = GameProfileInfo(
                    profile_name=str(item.get("profile_name") or name),
                    client_key=str(item.get("client_key") or ""),
                    client_secret=str(item.get("client_secret") or ""),
                    revisit_education=item.get("revisit_education") if isinstance(item.get("revisit_education"), dict) else {},
                    add_to_desktop=item.get("add_to_desktop") if isinstance(item.get("add_to_desktop"), dict) else {},
                )
        return profiles

    def save_all(self, profiles: Dict[str, GameProfileInfo], save_secret_flags: Dict[str, bool]) -> None:
        """
        将游戏档案写入本地 Config 目录下的配置文件（目录不存在时自动创建）
        """
        parent_dir = os.path.dirname(self.file_path)
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)
        payload: Dict[str, object] = {}
        for name, info in profiles.items():
            payload[name] = info.to_dict(include_secret=bool(save_secret_flags.get(name, False)))
        with open(self.file_path, "w", encoding="utf-8") as fp:
            json.dump(payload, fp, ensure_ascii=False, indent=2)


class ScenePanelView(ttk.LabelFrame):
    """
    单个奖励场景表单表现组件类（纯 UI 展示与表单数据读写）
    """

    def __init__(
        self,
        parent: tk.Widget,
        title: str,
        scene_code: str,
        on_check_icon: Callable[[str], None],
        on_upsert: Callable[[str], None],
    ) -> None:
        """
        初始化单场景配置表单界面
        """
        super().__init__(parent, text=title, padding=10)
        self.scene_code = scene_code  # 当前面板对应的场景编码
        self.status_var = tk.StringVar(value=STATUS_PREVIEW)  # 状态变量
        self.name_var = tk.StringVar(value="Coins")  # 奖励名称变量
        self.amount_var = tk.StringVar(value="100")  # 奖励数量变量
        self.icon_url_var = tk.StringVar(value="")  # 图标链接变量
        self.preview_var = tk.StringVar(value="")  # 客户端展示预览文本
        self.remote_info_var = tk.StringVar(value="尚未回查线上配置")  # 最近一次回查摘要

        self._build_ui(on_check_icon, on_upsert)
        self.name_var.trace_add("write", self._update_preview)
        self.amount_var.trace_add("write", self._update_preview)
        self._update_preview()

    def _build_ui(
        self,
        on_check_icon: Callable[[str], None],
        on_upsert: Callable[[str], None],
    ) -> None:
        """
        构建表单控件布局
        """
        self.columnconfigure(1, weight=1)

        ttk.Label(self, text="场景标识：").grid(row=0, column=0, sticky="w", pady=3)
        ttk.Label(self, text=self.scene_code, foreground="#1f5aa6").grid(row=0, column=1, columnspan=2, sticky="w", pady=3)

        ttk.Label(self, text="生效状态：").grid(row=1, column=0, sticky="w", pady=3)
        status_combo = ttk.Combobox(self, textvariable=self.status_var, values=VALID_STATUSES, state="readonly", width=18)
        status_combo.grid(row=1, column=1, sticky="w", pady=3)
        ttk.Label(self, text="PREVIEW=测试账号  ENABLED=线上/审核  DISABLED=停投", foreground="#666666").grid(
            row=2, column=1, columnspan=2, sticky="w", pady=(0, 4)
        )

        ttk.Label(self, text="奖励名称：").grid(row=3, column=0, sticky="w", pady=3)
        ttk.Entry(self, textvariable=self.name_var).grid(row=3, column=1, columnspan=2, sticky="ew", pady=3)

        ttk.Label(self, text="奖励数量：").grid(row=4, column=0, sticky="w", pady=3)
        ttk.Entry(self, textvariable=self.amount_var).grid(row=4, column=1, sticky="ew", pady=3)
        ttk.Label(self, textvariable=self.preview_var, foreground="#0b7a3e").grid(row=4, column=2, sticky="w", padx=(8, 0))

        ttk.Label(self, text="图标 URL：").grid(row=5, column=0, sticky="w", pady=3)
        ttk.Entry(self, textvariable=self.icon_url_var).grid(row=5, column=1, sticky="ew", pady=3)
        ttk.Button(self, text="检测图标", command=lambda: on_check_icon(self.scene_code)).grid(row=5, column=2, padx=(6, 0), pady=3)

        ttk.Label(self, text="线上回查：").grid(row=6, column=0, sticky="w", pady=3)
        ttk.Label(self, textvariable=self.remote_info_var, foreground="#555555", wraplength=380).grid(
            row=6, column=1, columnspan=2, sticky="w", pady=3
        )

        btn_row = ttk.Frame(self)
        btn_row.grid(row=7, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        ttk.Button(btn_row, text="更新此场景 (Upsert)", command=lambda: on_upsert(self.scene_code)).pack(side="right")

    def _update_preview(self, *_: object) -> None:
        """
        根据名称和数量实时更新客户端展示效果预览
        """
        name = self.name_var.get().strip() or "Coins"
        amount = self.amount_var.get().strip() or "0"
        self.preview_var.set(f"展示预览：{name} ×{amount}")

    def get_config(self) -> RewardConfigInfo:
        """
        从当前表单收集奖励配置信息对象
        """
        return RewardConfigInfo(
            reward_scene=self.scene_code,
            status=self.status_var.get().strip(),
            reward_name=self.name_var.get().strip(),
            reward_amount=self.amount_var.get().strip(),
            reward_icon_url=self.icon_url_var.get().strip(),
        )

    def set_config(self, data: Dict[str, object]) -> None:
        """
        将字典数据回填到表单控件
        """
        status = str(data.get("status") or STATUS_PREVIEW)
        if status in VALID_STATUSES:
            self.status_var.set(status)
        if "reward_name" in data and data.get("reward_name") is not None:
            self.name_var.set(str(data.get("reward_name")))
        if "reward_amount" in data and data.get("reward_amount") is not None:
            self.amount_var.set(str(data.get("reward_amount")))
        if "reward_icon_url" in data and data.get("reward_icon_url") is not None:
            self.icon_url_var.set(str(data.get("reward_icon_url")))

    def set_remote_summary(self, summary: str) -> None:
        """
        更新当前面板显示的线上回查摘要
        """
        self.remote_info_var.set(summary)


class RevisitRewardAppView:
    """
    TikTok 复访奖励配置外部工具主窗口视图类
    """

    def __init__(self, root: tk.Tk) -> None:
        """
        初始化主窗口界面与管理器
        """
        self.root = root  # Tk 根窗口
        self.root.title("TikTok 小游戏复访奖励配置工具（侧边栏 + 添加桌面）")
        self.root.geometry("1080x760")
        self.root.minsize(960, 680)

        self.api_mgr = RevisitRewardManager()  # OpenAPI 调用管理器
        self.store_mgr = ProfileStoreManager()  # 本地游戏档案管理器
        self.profiles: Dict[str, GameProfileInfo] = self.store_mgr.load_all()  # 已加载的游戏档案集合
        self.save_secret_flags: Dict[str, bool] = {k: bool(v.client_secret) for k, v in self.profiles.items()}  # 是否记住密钥标记
        self.last_query_items: Dict[str, Dict[str, object]] = {}  # 最近一次回查结果按场景缓存

        self.profile_name_var = tk.StringVar(value="")  # 当前选中的档案名
        self.client_key_var = tk.StringVar(value="")  # Client Key 输入变量
        self.client_secret_var = tk.StringVar(value="")  # Client Secret 输入变量
        self.show_secret_var = tk.BooleanVar(value=False)  # 是否明文显示密钥
        self.save_secret_var = tk.BooleanVar(value=True)  # 是否保存密钥到本地忽略文件（默认勾选）
        self.token_status_var = tk.StringVar(value="Token 状态：未获取")  # Token 状态展示文本
        self.busy_var = tk.BooleanVar(value=False)  # 是否正在执行网络请求

        self.scene_panels: Dict[str, ScenePanelView] = {}  # 两个场景面板映射
        self.secret_entry: Optional[ttk.Entry] = None  # 密钥输入框引用
        self.profile_combo: Optional[ttk.Combobox] = None  # 档案下拉框引用
        self.log_text: Optional[scrolledtext.ScrolledText] = None  # 日志文本框引用

        self._build_ui()
        self._refresh_profile_combo()
        self._schedule_token_timer()

    def _build_ui(self) -> None:
        """
        构建主窗口整体布局
        """
        container = ttk.Frame(self.root, padding=12)
        container.pack(fill="both", expand=True)
        container.columnconfigure(0, weight=1)
        container.rowconfigure(3, weight=1)

        # 1. 顶部：游戏档案与凭证区
        cred_frame = ttk.LabelFrame(container, text="1. 游戏档案与 OpenAPI 凭证（仅本机运行，不进入游戏包）", padding=10)
        cred_frame.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        cred_frame.columnconfigure(1, weight=1)
        cred_frame.columnconfigure(3, weight=1)

        ttk.Label(cred_frame, text="游戏档案：").grid(row=0, column=0, sticky="w", pady=3)
        self.profile_combo = ttk.Combobox(cred_frame, textvariable=self.profile_name_var, width=28)
        self.profile_combo.grid(row=0, column=1, sticky="ew", pady=3, padx=(0, 8))
        self.profile_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_profile_selected())

        profile_btns = ttk.Frame(cred_frame)
        profile_btns.grid(row=0, column=2, columnspan=2, sticky="w", pady=3)
        ttk.Button(profile_btns, text="保存当前档案", command=self._on_save_profile).pack(side="left", padx=(0, 6))
        ttk.Button(profile_btns, text="删除当前档案", command=self._on_delete_profile).pack(side="left", padx=(0, 12))
        ttk.Checkbutton(profile_btns, text="保存 Secret 到本地(.local.json)", variable=self.save_secret_var).pack(side="left")

        ttk.Label(cred_frame, text="Client Key：").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(cred_frame, textvariable=self.client_key_var).grid(row=1, column=1, sticky="ew", pady=3, padx=(0, 8))

        ttk.Label(cred_frame, text="Client Secret：").grid(row=1, column=2, sticky="w", pady=3)
        secret_box = ttk.Frame(cred_frame)
        secret_box.grid(row=1, column=3, sticky="ew", pady=3)
        secret_box.columnconfigure(0, weight=1)
        self.secret_entry = ttk.Entry(secret_box, textvariable=self.client_secret_var, show="*")
        self.secret_entry.grid(row=0, column=0, sticky="ew")
        ttk.Checkbutton(secret_box, text="显示", variable=self.show_secret_var, command=self._toggle_secret_visibility).grid(
            row=0, column=1, padx=(6, 0)
        )

        token_bar = ttk.Frame(cred_frame)
        token_bar.grid(row=2, column=0, columnspan=4, sticky="ew", pady=(6, 0))
        ttk.Button(token_bar, text="获取 / 刷新 Client Access Token", command=self._on_fetch_token).pack(side="left")
        ttk.Label(token_bar, textvariable=self.token_status_var, foreground="#1f5aa6").pack(side="left", padx=(12, 0))

        # 2. 中部：双场景配置区
        scenes_frame = ttk.Frame(container)
        scenes_frame.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        scenes_frame.columnconfigure(0, weight=1)
        scenes_frame.columnconfigure(1, weight=1)

        sidebar_panel = ScenePanelView(
            scenes_frame,
            title="2A. 侧边栏复访配置（REVISIT_EDUCATION）",
            scene_code=SCENE_REVISIT_EDUCATION,
            on_check_icon=self._on_check_icon,
            on_upsert=self._on_upsert_single,
        )
        sidebar_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.scene_panels[SCENE_REVISIT_EDUCATION] = sidebar_panel

        desktop_panel = ScenePanelView(
            scenes_frame,
            title="2B. 添加桌面配置（ADD_TO_DESKTOP）",
            scene_code=SCENE_ADD_TO_DESKTOP,
            on_check_icon=self._on_check_icon,
            on_upsert=self._on_upsert_single,
        )
        desktop_panel.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        self.scene_panels[SCENE_ADD_TO_DESKTOP] = desktop_panel

        # 3. 批量操作栏
        action_frame = ttk.LabelFrame(container, text="3. 批量操作与回查", padding=8)
        action_frame.grid(row=2, column=0, sticky="ew", pady=(0, 8))

        ttk.Button(action_frame, text="回查线上配置 (Query)", command=self._on_query_configs).pack(side="left", padx=(0, 6))
        ttk.Button(action_frame, text="回查结果填入表单", command=self._on_fill_from_query).pack(side="left", padx=(0, 6))
        ttk.Button(action_frame, text="复制侧边栏 → 添加桌面", command=self._on_copy_sidebar_to_desktop).pack(side="left", padx=(0, 12))

        ttk.Button(action_frame, text="一键更新双场景", command=self._on_upsert_both).pack(side="left", padx=(0, 6))
        ttk.Button(action_frame, text="双场景切 PREVIEW", command=lambda: self._on_switch_both_status(STATUS_PREVIEW)).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(action_frame, text="双场景切 ENABLED (提审)", command=lambda: self._on_switch_both_status(STATUS_ENABLED)).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(action_frame, text="双场景切 DISABLED (停投)", command=lambda: self._on_switch_both_status(STATUS_DISABLED)).pack(
            side="left", padx=(0, 6)
        )

        # 4. 底部：执行日志区
        log_frame = ttk.LabelFrame(container, text="4. 执行日志与回查明细（敏感密钥已自动脱敏）", padding=8)
        log_frame.grid(row=3, column=0, sticky="nsew")
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)

        self.log_text = scrolledtext.ScrolledText(log_frame, wrap="word", font=("Consolas", 9))
        self.log_text.grid(row=0, column=0, sticky="nsew")
        ttk.Button(log_frame, text="清空日志", command=self._clear_log).grid(row=1, column=0, sticky="e", pady=(6, 0))

        self._append_log("工具已就绪。请填写 Client Key / Client Secret，联调建议先设为 PREVIEW，提审前切为 ENABLED。")

    def _toggle_secret_visibility(self) -> None:
        """
        切换 Client Secret 的明文/密文显示
        """
        if self.secret_entry is not None:
            self.secret_entry.configure(show="" if self.show_secret_var.get() else "*")

    def _schedule_token_timer(self) -> None:
        """
        定时刷新界面上的 Token 剩余有效时间
        """
        token, remaining = self.api_mgr.get_cached_token_info()
        if token and remaining > 0:
            self.token_status_var.set(f"Token 状态：有效（剩余 {remaining // 60} 分 {remaining % 60} 秒）")
        else:
            self.token_status_var.set("Token 状态：未获取或已过期（调用接口时会自动获取）")
        self.root.after(1000, self._schedule_token_timer)

    def _refresh_profile_combo(self) -> None:
        """
        刷新本地档案下拉列表
        """
        if self.profile_combo is not None:
            self.profile_combo["values"] = sorted(self.profiles.keys())

    def _on_profile_selected(self) -> None:
        """
        选中历史游戏档案并回填到输入框
        """
        name = self.profile_name_var.get().strip()
        info = self.profiles.get(name)
        if not info:
            return
        self.client_key_var.set(info.client_key)
        self.client_secret_var.set(info.client_secret)
        if info.client_secret:
            self.save_secret_var.set(True)
        if info.revisit_education:
            self.scene_panels[SCENE_REVISIT_EDUCATION].set_config(info.revisit_education)
        if info.add_to_desktop:
            self.scene_panels[SCENE_ADD_TO_DESKTOP].set_config(info.add_to_desktop)
        self.api_mgr.clear_token_cache()
        self._append_log(f"已加载游戏档案：{name}")

    def _on_save_profile(self) -> None:
        """
        保存当前游戏参数为本地档案
        """
        name = self.profile_name_var.get().strip()
        if not name:
            messagebox.showwarning("提示", "请先在“游戏档案”输入框中填写一个档案名（例如游戏名称）。")
            return
        self._save_profile_by_name(name, is_auto=False)

    def _auto_save_profile(self, fallback_name: str) -> None:
        """
        更新场景时自动保存当前配置到本地档案（未填写档案名时以Client Key作为档案名）
        """
        name = self.profile_name_var.get().strip() or fallback_name.strip()
        if not name:
            return
        if not self.profile_name_var.get().strip():
            self.profile_name_var.set(name)
        self._save_profile_by_name(name, is_auto=True)

    def _save_profile_by_name(self, name: str, is_auto: bool) -> None:
        """
        按指定档案名将当前页面配置持久化到本地忽略文件
        """
        info = GameProfileInfo(
            profile_name=name,
            client_key=self.client_key_var.get().strip(),
            client_secret=self.client_secret_var.get().strip() if self.save_secret_var.get() else "",
            revisit_education=self.scene_panels[SCENE_REVISIT_EDUCATION].get_config().to_payload(),
            add_to_desktop=self.scene_panels[SCENE_ADD_TO_DESKTOP].get_config().to_payload(),
        )
        self.profiles[name] = info
        self.save_secret_flags[name] = self.save_secret_var.get()
        self.store_mgr.save_all(self.profiles, self.save_secret_flags)
        self._refresh_profile_combo()
        prefix = "已自动保存本地档案" if is_auto else "已保存本地档案"
        self._append_log(f"{prefix}：{name}（文件：{self.store_mgr.file_path}）")

    def _on_delete_profile(self) -> None:
        """
        删除当前选中的本地游戏档案
        """
        name = self.profile_name_var.get().strip()
        if not name or name not in self.profiles:
            messagebox.showinfo("提示", "当前没有可删除的已保存档案。")
            return
        if not messagebox.askyesno("确认删除", f"确定要删除本地档案“{name}”吗？"):
            return
        del self.profiles[name]
        self.save_secret_flags.pop(name, None)
        self.store_mgr.save_all(self.profiles, self.save_secret_flags)
        self.profile_name_var.set("")
        self._refresh_profile_combo()
        self._append_log(f"已删除本地档案：{name}")

    def _on_copy_sidebar_to_desktop(self) -> None:
        """
        将侧边栏配置的名称、数量、图标和状态复制到添加桌面面板
        """
        src = self.scene_panels[SCENE_REVISIT_EDUCATION].get_config().to_payload()
        src["reward_scene"] = SCENE_ADD_TO_DESKTOP
        self.scene_panels[SCENE_ADD_TO_DESKTOP].set_config(src)
        self._append_log("已将侧边栏配置复制到添加桌面面板。")

    def _on_check_icon(self, scene_code: str) -> None:
        """
        检测指定场景的奖励图标直链是否合规
        """
        icon_url = self.scene_panels[scene_code].icon_url_var.get().strip()
        if not icon_url:
            messagebox.showwarning("提示", "请先填写图标 HTTPS URL。")
            return

        def worker() -> None:
            self._log_async(f"[{scene_code}] 开始检测图标直链：{icon_url}")
            check = self.api_mgr.check_icon_url(icon_url)
            prefix = "成功" if check.ok else "失败"
            self._log_async(f"[{scene_code}] 图标检测{prefix}：{check.message}")
            if not check.ok:
                self.root.after(0, lambda: messagebox.showwarning("图标检测未通过", f"{scene_code}\n{check.message}"))

        self._run_background(worker)

    def _on_fetch_token(self) -> None:
        """
        手动获取或强制刷新 Client Access Token
        """
        key = self.client_key_var.get().strip()
        secret = self.client_secret_var.get().strip()
        if not key or not secret:
            messagebox.showwarning("提示", "请先填写 Client Key 和 Client Secret。")
            return

        def worker() -> None:
            self._log_async("正在请求 Client Access Token ...")
            res = self.api_mgr.fetch_client_access_token(key, secret, force_refresh=True)
            if res.ok:
                expires = res.data.get("expires_in", 7200)
                self._log_async(f"获取 Client Access Token 成功，有效期 {expires} 秒。")
            else:
                self._log_async(f"获取 Token 失败：{res.error_message}")
                self.root.after(0, lambda: messagebox.showerror("获取 Token 失败", res.error_message))

        self._run_background(worker)

    def _on_upsert_single(self, scene_code: str) -> None:
        """
        校验并更新单个场景的奖励配置
        """
        cfg = self.scene_panels[scene_code].get_config()
        if not self._validate_before_upsert([cfg]):
            return
        self._execute_upsert_batch([cfg])

    def _on_upsert_both(self) -> None:
        """
        校验并同时更新侧边栏和添加桌面两个场景的配置
        """
        configs = [
            self.scene_panels[SCENE_REVISIT_EDUCATION].get_config(),
            self.scene_panels[SCENE_ADD_TO_DESKTOP].get_config(),
        ]
        if not self._validate_before_upsert(configs):
            return
        self._execute_upsert_batch(configs)

    def _on_switch_both_status(self, target_status: str) -> None:
        """
        一键将两个场景状态切换为指定值并全量 Upsert
        """
        if target_status == STATUS_ENABLED:
            ok = messagebox.askyesno(
                "确认切换为 ENABLED",
                "切换为 ENABLED 后，线上满足条件的玩家和平台审核员都将可见。\n请确认客户端发奖代码已就绪且奖励文案无误，是否继续？",
            )
            if not ok:
                return
        elif target_status == STATUS_DISABLED:
            ok = messagebox.askyesno("确认停投（DISABLED）", "确定要将两个场景均设为 DISABLED 暂停下发吗？")
            if not ok:
                return

        self.scene_panels[SCENE_REVISIT_EDUCATION].status_var.set(target_status)
        self.scene_panels[SCENE_ADD_TO_DESKTOP].status_var.set(target_status)
        self._on_upsert_both()

    def _validate_before_upsert(self, configs: List[RewardConfigInfo]) -> bool:
        """
        在发起 Upsert 前执行参数校验并弹出错误或警告确认
        """
        all_errors: List[str] = []
        all_warnings: List[str] = []
        for cfg in configs:
            errs, warns = self.api_mgr.validate_config(cfg)
            all_errors.extend([f"[{cfg.reward_scene}] {e}" for e in errs])
            all_warnings.extend([f"[{cfg.reward_scene}] {w}" for w in warns])

        if all_errors:
            messagebox.showerror("参数校验未通过", "\n".join(all_errors))
            return False
        if all_warnings:
            return messagebox.askyesno("参数提示", "\n".join(all_warnings) + "\n\n是否仍继续提交？")
        return True

    def _execute_upsert_batch(self, configs: List[RewardConfigInfo]) -> None:
        """
        后台依次执行一个或多个场景的 Upsert，并在更新前自动保存本地配置、完成后自动回查
        """
        key = self.client_key_var.get().strip()
        secret = self.client_secret_var.get().strip()
        if not key or not secret:
            messagebox.showwarning("提示", "请先填写 Client Key 和 Client Secret。")
            return

        # 更新任一场景时自动保存当前完整配置到本地档案
        self._auto_save_profile(fallback_name=key)

        def worker() -> None:
            token_res = self.api_mgr.fetch_client_access_token(key, secret, force_refresh=False)
            if not token_res.ok:
                self._log_async(f"获取 Token 失败：{token_res.error_message}")
                self.root.after(0, lambda: messagebox.showerror("鉴权失败", token_res.error_message))
                return

            token = str(token_res.data.get("access_token") or "")
            all_ok = True
            for cfg in configs:
                payload = cfg.to_payload()
                self._log_async(f"[{cfg.reward_scene}] 提交 Upsert：{json.dumps(payload, ensure_ascii=False)}")
                res = self.api_mgr.upsert_reward_config(token, cfg)
                if res.ok:
                    self._log_async(f"[{cfg.reward_scene}] Upsert 成功（HTTP {res.status_code}）：{res.raw_text}")
                else:
                    all_ok = False
                    self._log_async(f"[{cfg.reward_scene}] Upsert 失败：{res.error_message}")

            # 无论是否全部成功都执行一次回查，便于立即核对平台实际生效值
            self._query_and_update_ui(token)
            if all_ok:
                self.root.after(0, lambda: messagebox.showinfo("更新成功", "奖励配置已更新并完成线上回查，请在界面核对 status 与 reward_icon_asset_id。"))
            else:
                self.root.after(0, lambda: messagebox.showerror("部分或全部失败", "Upsert 存在失败项，请查看底部日志排查。"))

        self._run_background(worker)

    def _on_query_configs(self) -> None:
        """
        回查平台当前两个场景的奖励配置
        """
        key = self.client_key_var.get().strip()
        secret = self.client_secret_var.get().strip()
        if not key or not secret:
            messagebox.showwarning("提示", "请先填写 Client Key 和 Client Secret。")
            return

        def worker() -> None:
            token_res = self.api_mgr.fetch_client_access_token(key, secret, force_refresh=False)
            if not token_res.ok:
                self._log_async(f"获取 Token 失败：{token_res.error_message}")
                self.root.after(0, lambda: messagebox.showerror("鉴权失败", token_res.error_message))
                return
            token = str(token_res.data.get("access_token") or "")
            self._query_and_update_ui(token)

        self._run_background(worker)

    def _query_and_update_ui(self, token: str) -> None:
        """
        执行 Query 接口并将结果刷新到各场景回查摘要区
        """
        self._log_async("正在回查线上奖励配置（GET /v2/sg/minis/reward_configs）...")
        res = self.api_mgr.query_reward_configs(token)
        if not res.ok:
            self._log_async(f"回查失败：{res.error_message}")
            return

        pretty = json.dumps(res.data, ensure_ascii=False, indent=2) if res.data else res.raw_text
        self._log_async(f"回查成功（HTTP {res.status_code}）：\n{pretty}")

        items = self.api_mgr.extract_configs_from_query(res.data)
        mapped: Dict[str, Dict[str, object]] = {}
        for item in items:
            scene = str(item.get("reward_scene") or "")
            if scene:
                mapped[scene] = item
        self.last_query_items = mapped

        def update_labels() -> None:
            for scene_code, panel in self.scene_panels.items():
                item = mapped.get(scene_code)
                if not item:
                    panel.set_remote_summary("线上尚未配置该场景")
                    continue
                summary = (
                    f"status={item.get('status', '')} | "
                    f"{item.get('reward_name', '')} ×{item.get('reward_amount', '')} | "
                    f"version={item.get('config_version', '-')} | "
                    f"asset_id={item.get('reward_icon_asset_id', '未转存')}"
                )
                panel.set_remote_summary(summary)

        self.root.after(0, update_labels)

    def _on_fill_from_query(self) -> None:
        """
        将最近一次回查得到的线上配置回填到编辑表单
        """
        if not self.last_query_items:
            messagebox.showinfo("提示", "请先点击“回查线上配置 (Query)”。")
            return
        filled = 0
        for scene_code, panel in self.scene_panels.items():
            item = self.last_query_items.get(scene_code)
            if item:
                panel.set_config(item)
                filled += 1
        self._append_log(f"已将 {filled} 个场景的线上回查配置填入表单。")

    def _run_background(self, target: Callable[[], None]) -> None:
        """
        在后台线程执行网络操作，避免界面卡顿或重复点击
        """
        if self.busy_var.get():
            messagebox.showinfo("提示", "当前已有请求正在执行，请稍候。")
            return

        def wrapped() -> None:
            self.root.after(0, lambda: self.busy_var.set(True))
            try:
                target()
            finally:
                self.root.after(0, lambda: self.busy_var.set(False))

        threading.Thread(target=wrapped, daemon=True).start()

    def _log_async(self, text: str) -> None:
        """
        线程安全地追加日志
        """
        self.root.after(0, lambda: self._append_log(text))

    def _append_log(self, text: str) -> None:
        """
        向底部日志区追加带时间戳的日志行
        """
        if self.log_text is None:
            return
        ts = time.strftime("%H:%M:%S")
        self.log_text.insert("end", f"[{ts}] {text}\n")
        self.log_text.see("end")

    def _clear_log(self) -> None:
        """
        清空底部日志区内容
        """
        if self.log_text is not None:
            self.log_text.delete("1.0", "end")


def main() -> None:
    """
    工具启动入口
    """
    root = tk.Tk()
    RevisitRewardAppView(root)
    root.mainloop()


if __name__ == "__main__":
    main()
