# -*- coding: utf-8 -*-
"""
TikTok 小游戏复访奖励配置 OpenAPI 客户端与数据模型（纯标准库，无外部依赖）。
"""

from dataclasses import dataclass, asdict
import json
import re
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, List, Optional, Tuple


SCENE_REVISIT_EDUCATION = "REVISIT_EDUCATION"  # 侧边栏复访场景标识
SCENE_ADD_TO_DESKTOP = "ADD_TO_DESKTOP"  # 添加桌面场景标识
VALID_SCENES = (SCENE_REVISIT_EDUCATION, SCENE_ADD_TO_DESKTOP)  # 支持的场景枚举

STATUS_PREVIEW = "PREVIEW"  # 仅测试账号可见
STATUS_ENABLED = "ENABLED"  # 线上用户及审核员可见
STATUS_DISABLED = "DISABLED"  # 暂停下发
VALID_STATUSES = (STATUS_PREVIEW, STATUS_ENABLED, STATUS_DISABLED)  # 支持的状态枚举

DEFAULT_TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"  # 获取Client Access Token地址
DEFAULT_UPSERT_URL = "https://open.tiktokapis.com/v2/sg/minis/reward_configs/upsert"  # 创建或更新配置地址（末尾无斜杠）
DEFAULT_QUERY_URL = "https://open.tiktokapis.com/v2/sg/minis/reward_configs"  # 回查配置地址

CJK_PATTERN = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")  # 中文字符匹配正则
AMOUNT_PATTERN = re.compile(r"^[0-9]+(\.[0-9]+)?[KM]?$")  # 数量文案格式正则（整数或K/M简写）


@dataclass
class RewardConfigInfo:
    """
    单场景复访奖励配置信息类
    """
    reward_scene: str  # 奖励场景（REVISIT_EDUCATION 或 ADD_TO_DESKTOP）
    status: str  # 生效状态（PREVIEW / ENABLED / DISABLED）
    reward_name: str  # 展示用英文奖励名称
    reward_amount: str  # 展示用数量文案（不含乘号或加号）
    reward_icon_url: str  # 180x180 PNG 图标公开 HTTPS 地址

    def to_payload(self) -> Dict[str, str]:
        """
        转换为 Upsert 接口所需的全量 5 字段请求字典
        """
        return {
            "reward_scene": self.reward_scene.strip(),
            "status": self.status.strip(),
            "reward_name": self.reward_name.strip(),
            "reward_amount": self.reward_amount.strip(),
            "reward_icon_url": self.reward_icon_url.strip(),
        }


@dataclass
class GameProfileInfo:
    """
    本地游戏配置档案信息类
    """
    profile_name: str  # 档案名称（如游戏名）
    client_key: str  # TikTok 应用 Client Key
    client_secret: str  # TikTok 应用 Client Secret（仅可选保存于本地忽略文件）
    revisit_education: Dict[str, str]  # 侧边栏复访配置字典
    add_to_desktop: Dict[str, str]  # 添加桌面配置字典

    def to_dict(self, include_secret: bool = False) -> Dict[str, object]:
        """
        序列化为可落盘字典（默认不写入 client_secret）
        """
        data = asdict(self)
        if not include_secret:
            data["client_secret"] = ""
        return data


@dataclass
class IconCheckInfo:
    """
    奖励图标直链检测结果信息类
    """
    ok: bool  # 是否满足全部规范要求
    message: str  # 校验说明文案
    width: int = 0  # 图片宽度（像素）
    height: int = 0  # 图片高度（像素）
    content_type: str = ""  # HTTP 响应内容类型
    size_bytes: int = 0  # 图片字节大小


@dataclass
class ApiCallResult:
    """
    OpenAPI 请求通用返回信息类
    """
    ok: bool  # 本次调用是否成功
    status_code: int  # HTTP 状态码（网络异常时为0）
    data: Dict[str, object]  # 解析后的 JSON 数据
    raw_text: str  # 原始响应文本
    error_message: str = ""  # 失败说明信息


class RevisitRewardManager:
    """
    TikTok 复访奖励 OpenAPI 管理类（负责鉴权缓存、参数校验、图标检测、Upsert 与 Query）
    """

    def __init__(
        self,
        token_url: str = DEFAULT_TOKEN_URL,
        upsert_url: str = DEFAULT_UPSERT_URL,
        query_url: str = DEFAULT_QUERY_URL,
        timeout: int = 20,
    ) -> None:
        """
        初始化 OpenAPI 管理实例
        """
        self.token_url = token_url  # Token 接口地址
        self.upsert_url = upsert_url  # Upsert 接口地址
        self.query_url = query_url  # Query 接口地址
        self.timeout = timeout  # 网络请求超时秒数
        self._cached_token = ""  # 当前缓存的 Client Access Token
        self._cached_client_key = ""  # 缓存 Token 对应的 Client Key
        self._token_expire_at = 0.0  # Token 过期时间戳（秒）

    def get_cached_token_info(self) -> Tuple[str, int]:
        """
        获取当前缓存 Token 及其剩余有效秒数
        """
        remaining = int(max(0.0, self._token_expire_at - time.time()))
        if remaining <= 0:
            return "", 0
        return self._cached_token, remaining

    def clear_token_cache(self) -> None:
        """
        清空本地缓存的 Token
        """
        self._cached_token = ""
        self._cached_client_key = ""
        self._token_expire_at = 0.0

    def validate_config(self, config: RewardConfigInfo) -> Tuple[List[str], List[str]]:
        """
        校验单条奖励配置是否满足官方文档要求，返回 (错误列表, 警告列表)
        """
        errors: List[str] = []
        warnings: List[str] = []

        scene = config.reward_scene.strip()
        status = config.status.strip()
        name = config.reward_name.strip()
        amount = config.reward_amount.strip()
        icon_url = config.reward_icon_url.strip()

        if scene not in VALID_SCENES:
            errors.append(f"reward_scene 无效：{scene}，必须是 {VALID_SCENES}")
        if status not in VALID_STATUSES:
            errors.append(f"status 无效：{status}，必须是 {VALID_STATUSES}")

        if not name:
            errors.append("奖励名称（reward_name）不能为空")
        else:
            if CJK_PATTERN.search(name):
                errors.append("奖励名称（reward_name）不能包含中文，平台不会自动翻译，请填写英文或目标市场通用语言")
            if len(name) > 12:
                warnings.append(f"奖励名称长度为 {len(name)} 字符，官方建议 12 字符以内")

        if not amount:
            errors.append("奖励数量（reward_amount）不能为空")
        else:
            if amount[0] in ("x", "X", "×", "+"):
                errors.append("奖励数量（reward_amount）不能自带 x / × / + 前缀，客户端会自动拼接乘号")
            elif not AMOUNT_PATTERN.match(amount):
                warnings.append(f"奖励数量 '{amount}' 不是标准的整数或 K/M 简写（例如 1000、2K），请确认展示效果")

        if not icon_url:
            errors.append("奖励图标链接（reward_icon_url）不能为空")
        elif not icon_url.lower().startswith("https://"):
            errors.append("奖励图标链接（reward_icon_url）必须使用 HTTPS 协议")
        elif "github.com/" in icon_url and "/blob/" in icon_url:
            errors.append("检测到 GitHub 网页预览链接（/blob/），请改用 raw.githubusercontent.com 直链")

        return errors, warnings

    def check_icon_url(self, icon_url: str) -> IconCheckInfo:
        """
        以无 Cookie 的公开 HTTPS GET 请求校验图标直链是否可访问、是否为 180x180 PNG
        """
        url = icon_url.strip()
        if not url.lower().startswith("https://"):
            return IconCheckInfo(ok=False, message="图标 URL 必须以 https:// 开头")
        if "github.com/" in url and "/blob/" in url:
            return IconCheckInfo(ok=False, message="这是 GitHub 网页地址（/blob/），不是图片直链，请改为 raw.githubusercontent.com")

        req = urllib.request.Request(
            url,
            method="GET",
            headers={"User-Agent": "TikTokRevisitRewardTool/1.0"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                status_code = getattr(resp, "status", 200)
                content_type = resp.headers.get("Content-Type", "")
                raw = resp.read(5 * 1024 * 1024)
        except urllib.error.HTTPError as err:
            return IconCheckInfo(ok=False, message=f"HTTP 请求失败：状态码 {err.code}")
        except Exception as err:
            return IconCheckInfo(ok=False, message=f"无法访问图标链接：{err}")

        if status_code != 200:
            return IconCheckInfo(ok=False, message=f"图标响应状态码异常：{status_code}", content_type=content_type)

        if len(raw) < 24 or raw[:8] != b"\x89PNG\r\n\x1a\n" or raw[12:16] != b"IHDR":
            return IconCheckInfo(
                ok=False,
                message=f"返回内容不是有效的 PNG 图片（Content-Type: {content_type or '未知'}）",
                content_type=content_type,
                size_bytes=len(raw),
            )

        width, height = struct.unpack(">II", raw[16:24])
        if width != 180 or height != 180:
            return IconCheckInfo(
                ok=False,
                message=f"PNG 尺寸为 {width}×{height} px，官方要求必须为 180×180 px",
                width=width,
                height=height,
                content_type=content_type,
                size_bytes=len(raw),
            )

        return IconCheckInfo(
            ok=True,
            message=f"校验通过：公开 PNG 图标，尺寸 {width}×{height} px，大小 {len(raw) / 1024:.1f} KB",
            width=width,
            height=height,
            content_type=content_type,
            size_bytes=len(raw),
        )

    def fetch_client_access_token(self, client_key: str, client_secret: str, force_refresh: bool = False) -> ApiCallResult:
        """
        获取或复用缓存的 Client Access Token（client_credentials 授权模式）
        """
        key = client_key.strip()
        secret = client_secret.strip()
        if not key or not secret:
            return ApiCallResult(ok=False, status_code=0, data={}, raw_text="", error_message="Client Key 和 Client Secret 不能为空")

        now = time.time()
        if (
            not force_refresh
            and self._cached_token
            and self._cached_client_key == key
            and self._token_expire_at - now > 120
        ):
            remaining = int(self._token_expire_at - now)
            return ApiCallResult(
                ok=True,
                status_code=200,
                data={"access_token": self._cached_token, "expires_in": remaining, "cached": True},
                raw_text="",
            )

        form_body = urllib.parse.urlencode(
            {
                "client_key": key,
                "client_secret": secret,
                "grant_type": "client_credentials",
            }
        ).encode("utf-8")

        req = urllib.request.Request(
            self.token_url,
            data=form_body,
            method="POST",
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "User-Agent": "TikTokRevisitRewardTool/1.0",
            },
        )
        result = self._execute_json_request(req)
        if not result.ok:
            return result

        access_token = str(result.data.get("access_token") or "")
        if not access_token:
            err_desc = result.data.get("error_description") or result.data.get("error") or "响应中缺少 access_token"
            return ApiCallResult(
                ok=False,
                status_code=result.status_code,
                data=result.data,
                raw_text=result.raw_text,
                error_message=f"获取 Token 失败：{err_desc}",
            )

        expires_in = int(result.data.get("expires_in") or 7200)
        self._cached_token = access_token
        self._cached_client_key = key
        self._token_expire_at = time.time() + expires_in
        return result

    def upsert_reward_config(self, access_token: str, config: RewardConfigInfo) -> ApiCallResult:
        """
        调用 Upsert 接口创建或全量覆盖指定场景的奖励配置
        """
        token = access_token.strip()
        if not token:
            return ApiCallResult(ok=False, status_code=0, data={}, raw_text="", error_message="缺少有效的 Client Access Token")

        errors, _ = self.validate_config(config)
        if errors:
            return ApiCallResult(ok=False, status_code=0, data={}, raw_text="", error_message="；".join(errors))

        payload_bytes = json.dumps(config.to_payload(), ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.upsert_url,
            data=payload_bytes,
            method="POST",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "User-Agent": "TikTokRevisitRewardTool/1.0",
            },
        )
        return self._execute_json_request(req)

    def query_reward_configs(self, access_token: str, reward_scene: Optional[str] = None) -> ApiCallResult:
        """
        调用 Query 接口回查奖励配置（不传 reward_scene 时返回全部场景）
        """
        token = access_token.strip()
        if not token:
            return ApiCallResult(ok=False, status_code=0, data={}, raw_text="", error_message="缺少有效的 Client Access Token")

        url = self.query_url
        if reward_scene:
            url = f"{url}?{urllib.parse.urlencode({'reward_scene': reward_scene.strip()})}"

        req = urllib.request.Request(
            url,
            method="GET",
            headers={
                "Authorization": f"Bearer {token}",
                "User-Agent": "TikTokRevisitRewardTool/1.0",
            },
        )
        return self._execute_json_request(req)

    def _execute_json_request(self, req: urllib.request.Request) -> ApiCallResult:
        """
        执行 HTTP 请求并统一解析 JSON 响应与业务错误码
        """
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                status_code = getattr(resp, "status", 200)
                raw_text = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as err:
            raw_text = err.read().decode("utf-8", errors="replace") if err.fp else ""
            parsed = self._try_parse_json(raw_text)
            msg = self._extract_error_message(parsed, f"HTTP {err.code}")
            return ApiCallResult(ok=False, status_code=err.code, data=parsed, raw_text=raw_text, error_message=msg)
        except Exception as err:
            return ApiCallResult(ok=False, status_code=0, data={}, raw_text="", error_message=f"网络请求失败：{err}")

        parsed = self._try_parse_json(raw_text)
        err_obj = parsed.get("error")
        if isinstance(err_obj, dict):
            code = str(err_obj.get("code") or "")
            if code and code.lower() != "ok":
                msg = self._extract_error_message(parsed, f"业务错误码 {code}")
                return ApiCallResult(ok=False, status_code=status_code, data=parsed, raw_text=raw_text, error_message=msg)
        elif isinstance(err_obj, str) and err_obj:
            msg = self._extract_error_message(parsed, err_obj)
            return ApiCallResult(ok=False, status_code=status_code, data=parsed, raw_text=raw_text, error_message=msg)

        return ApiCallResult(ok=True, status_code=status_code, data=parsed, raw_text=raw_text)

    @staticmethod
    def _try_parse_json(raw_text: str) -> Dict[str, object]:
        """
        尝试将响应文本解析为字典，失败时返回空字典
        """
        if not raw_text:
            return {}
        try:
            obj = json.loads(raw_text)
            return obj if isinstance(obj, dict) else {"value": obj}
        except Exception:
            return {}

    @staticmethod
    def _extract_error_message(parsed: Dict[str, object], fallback: str) -> str:
        """
        从 TikTok OpenAPI 响应字典中提取可读错误说明
        """
        err_obj = parsed.get("error")
        if isinstance(err_obj, dict):
            code = err_obj.get("code", "")
            message = err_obj.get("message", "")
            log_id = err_obj.get("log_id", "")
            parts = [p for p in (str(code), str(message)) if p]
            if log_id:
                parts.append(f"log_id={log_id}")
            if parts:
                return " | ".join(parts)
        desc = parsed.get("error_description") or parsed.get("message")
        if desc:
            return f"{fallback} | {desc}"
        return fallback

    @staticmethod
    def extract_configs_from_query(data: Dict[str, object]) -> List[Dict[str, object]]:
        """
        兼容不同层级结构，从 Query 接口响应中提取奖励配置列表
        """
        if not isinstance(data, dict):
            return []
        inner = data.get("data")
        if isinstance(inner, dict):
            for key in ("reward_configs", "configs", "list", "items"):
                val = inner.get(key)
                if isinstance(val, list):
                    return [item for item in val if isinstance(item, dict)]
            if "reward_scene" in inner:
                return [inner]
        elif isinstance(inner, list):
            return [item for item in inner if isinstance(item, dict)]

        for key in ("reward_configs", "configs"):
            val = data.get(key)
            if isinstance(val, list):
                return [item for item in val if isinstance(item, dict)]
        return []
