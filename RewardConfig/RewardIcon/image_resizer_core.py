# -*- coding: utf-8 -*-
"""
图片分辨率自动调整核心模块（Info 信息类 + Manager 管理类）。
默认将图片调整为 180x180 px，小图放大、大图缩小，支持多种缩放模式与格式输出。
"""

from dataclasses import dataclass, field
import os
import uuid
from typing import Callable, List, Optional, Tuple

from PIL import Image, ImageOps


DEFAULT_TARGET_WIDTH = 180  # 默认目标宽度（像素）
DEFAULT_TARGET_HEIGHT = 180  # 默认目标高度（像素）
MAX_TARGET_SIZE = 16384  # 允许设置的最大单边分辨率（像素）

MODE_CONTAIN = "contain"  # 等比缩放并居中补边（不拉伸变形）
MODE_STRETCH = "stretch"  # 直接拉伸至目标尺寸
MODE_COVER = "cover"  # 等比缩放并居中裁剪填充
VALID_MODES = (MODE_CONTAIN, MODE_STRETCH, MODE_COVER)  # 支持的缩放模式集合

FORMAT_KEEP = "keep"  # 保持原图格式
FORMAT_PNG = "png"  # 统一转为 PNG 格式
VALID_FORMATS = (FORMAT_KEEP, FORMAT_PNG)  # 支持的输出格式选项

ACTION_UPSCALED = "upscaled"  # 放大动作标识
ACTION_DOWNSCALED = "downscaled"  # 缩小动作标识
ACTION_RESIZED = "resized"  # 混合调整动作标识
ACTION_SKIPPED = "skipped"  # 跳过动作标识
ACTION_FAILED = "failed"  # 失败动作标识

SUPPORTED_EXTENSIONS = (
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".bmp",
    ".tif",
    ".tiff",
    ".gif",
)  # 支持处理的图片扩展名集合

ALPHA_CAPABLE_FORMATS = {"PNG", "WEBP", "TIFF", "GIF"}  # 支持透明通道的输出格式集合


@dataclass
class ResizeOptionInfo:
    """
    图片分辨率调整参数信息类
    """

    target_width: int = DEFAULT_TARGET_WIDTH  # 目标宽度（像素）
    target_height: int = DEFAULT_TARGET_HEIGHT  # 目标高度（像素）
    scale_mode: str = MODE_CONTAIN  # 缩放模式（contain / stretch / cover）
    output_format: str = FORMAT_PNG  # 输出格式策略（png / keep，默认统一转为 PNG）
    overwrite: bool = True  # 是否直接覆盖原图
    output_dir_name: str = "resized"  # 非覆盖模式下的输出子目录名或绝对路径
    recursive: bool = False  # 扫描目录时是否包含子目录
    skip_matched: bool = True  # 原图已满足目标尺寸和格式时是否跳过


@dataclass
class ImageFileInfo:
    """
    单张待处理图片的基础信息类
    """

    file_path: str  # 图片绝对路径
    file_name: str  # 图片文件名
    width: int = 0  # 当前宽度（像素）
    height: int = 0  # 当前高度（像素）
    image_format: str = ""  # 图片格式标识（如 PNG / JPEG）
    planned_action: str = ""  # 预计执行动作中文描述
    error_message: str = ""  # 读取失败时的错误信息


@dataclass
class ResizeItemResultInfo:
    """
    单张图片分辨率调整结果信息类
    """

    source_path: str  # 源图片路径
    output_path: str  # 输出图片路径
    src_width: int = 0  # 原图宽度（像素）
    src_height: int = 0  # 原图高度（像素）
    dst_width: int = 0  # 输出宽度（像素）
    dst_height: int = 0  # 输出高度（像素）
    action: str = ACTION_FAILED  # 执行动作标识（upscaled / downscaled / resized / skipped / failed）
    message: str = ""  # 结果说明文案


@dataclass
class ResizeBatchSummaryInfo:
    """
    批量图片分辨率调整汇总信息类
    """

    total_count: int = 0  # 总处理文件数
    upscaled_count: int = 0  # 放大成功数
    downscaled_count: int = 0  # 缩小成功数
    resized_count: int = 0  # 混合调整成功数
    skipped_count: int = 0  # 跳过数
    failed_count: int = 0  # 失败数
    results: List[ResizeItemResultInfo] = field(default_factory=list)  # 每张图片的处理结果明细列表


class ImageResizeManager:
    """
    图片扫描、信息读取与分辨率自动调整管理类
    """

    def __init__(self) -> None:
        """
        初始化图片分辨率调整管理器
        """
        self._resampling = Image.Resampling.LANCZOS  # 高质量缩放重采样算法（Lanczos）

    def validate_options(self, options: ResizeOptionInfo) -> Optional[str]:
        """
        校验调整参数是否合法，合法返回 None，否则返回中文错误原因
        """
        if not isinstance(options.target_width, int) or not isinstance(options.target_height, int):
            return "目标宽度和高度必须是正整数"
        if options.target_width <= 0 or options.target_height <= 0:
            return "目标宽度和高度必须大于 0"
        if options.target_width > MAX_TARGET_SIZE or options.target_height > MAX_TARGET_SIZE:
            return f"目标分辨率单边不能超过 {MAX_TARGET_SIZE} px"
        if options.scale_mode not in VALID_MODES:
            return f"不支持的缩放模式：{options.scale_mode}"
        if options.output_format not in VALID_FORMATS:
            return f"不支持的输出格式策略：{options.output_format}"
        if not options.overwrite and not options.output_dir_name.strip():
            return "输出到子目录模式下，输出目录名称不能为空"
        return None

    def is_supported_image(self, file_path: str) -> bool:
        """
        判断指定文件路径是否为受支持的图片格式
        """
        if not file_path or not os.path.isfile(file_path):
            return False
        ext = os.path.splitext(file_path)[1].lower()
        return ext in SUPPORTED_EXTENSIONS

    def scan_directory(
        self,
        folder_path: str,
        recursive: bool = False,
        exclude_dir_name: str = "",
    ) -> List[str]:
        """
        扫描指定目录下的所有受支持图片文件，返回按路径排序的绝对路径列表
        """
        abs_folder = os.path.abspath(folder_path)
        if not os.path.isdir(abs_folder):
            return []

        excluded_abs = ""
        cleaned_exclude = exclude_dir_name.strip()
        if cleaned_exclude:
            if os.path.isabs(cleaned_exclude):
                excluded_abs = os.path.normcase(os.path.abspath(cleaned_exclude))
            else:
                excluded_abs = os.path.normcase(os.path.abspath(os.path.join(abs_folder, cleaned_exclude)))

        matched_files: List[str] = []
        if not recursive:
            for entry in os.listdir(abs_folder):
                full_path = os.path.join(abs_folder, entry)
                if self.is_supported_image(full_path):
                    matched_files.append(os.path.abspath(full_path))
        else:
            for root, dirs, files in os.walk(abs_folder):
                norm_root = os.path.normcase(os.path.abspath(root))
                if excluded_abs and (norm_root == excluded_abs or norm_root.startswith(excluded_abs + os.sep)):
                    dirs[:] = []
                    continue
                if excluded_abs:
                    dirs[:] = [
                        d for d in dirs
                        if os.path.normcase(os.path.abspath(os.path.join(root, d))) != excluded_abs
                    ]
                for name in files:
                    full_path = os.path.join(root, name)
                    if self.is_supported_image(full_path):
                        matched_files.append(os.path.abspath(full_path))

        matched_files.sort(key=lambda p: p.lower())
        return matched_files

    def collect_input_files(
        self,
        input_paths: List[str],
        recursive: bool = False,
        exclude_dir_name: str = "",
    ) -> List[str]:
        """
        汇总混合输入路径（文件或文件夹）中的所有受支持图片并去重
        """
        seen = set()
        result: List[str] = []
        for raw_path in input_paths:
            if not raw_path:
                continue
            abs_path = os.path.abspath(raw_path)
            if os.path.isdir(abs_path):
                candidates = self.scan_directory(abs_path, recursive=recursive, exclude_dir_name=exclude_dir_name)
            elif self.is_supported_image(abs_path):
                candidates = [abs_path]
            else:
                candidates = []

            for item in candidates:
                key = os.path.normcase(item)
                if key not in seen:
                    seen.add(key)
                    result.append(item)

        return result

    def classify_resize_action(
        self,
        src_width: int,
        src_height: int,
        dst_width: int,
        dst_height: int,
    ) -> str:
        """
        根据原图与目标尺寸判断缩放方向（放大、缩小、混合调整或已匹配）
        """
        if src_width == dst_width and src_height == dst_height:
            return ACTION_SKIPPED
        if src_width <= dst_width and src_height <= dst_height:
            return ACTION_UPSCALED
        if src_width >= dst_width and src_height >= dst_height:
            return ACTION_DOWNSCALED
        return ACTION_RESIZED

    def get_action_label(self, action: str) -> str:
        """
        将动作标识转换为中文展示文案
        """
        mapping = {
            ACTION_UPSCALED: "放大",
            ACTION_DOWNSCALED: "缩小",
            ACTION_RESIZED: "等比调整",
            ACTION_SKIPPED: "已匹配/跳过",
            ACTION_FAILED: "失败",
        }
        return mapping.get(action, action)

    def inspect_image(self, file_path: str, options: ResizeOptionInfo) -> ImageFileInfo:
        """
        读取单张图片的尺寸与格式信息，并计算预计执行的缩放动作
        """
        abs_path = os.path.abspath(file_path)
        file_name = os.path.basename(abs_path)
        try:
            with Image.open(abs_path) as img:
                transposed = ImageOps.exif_transpose(img)
                width, height = transposed.size
                img_format = (img.format or os.path.splitext(file_name)[1].lstrip(".")).upper()
        except Exception as err:
            return ImageFileInfo(
                file_path=abs_path,
                file_name=file_name,
                planned_action="读取失败",
                error_message=str(err),
            )

        action = self.classify_resize_action(width, height, options.target_width, options.target_height)
        if action == ACTION_SKIPPED and options.output_format == FORMAT_PNG and img_format != "PNG":
            planned = "转 PNG"
        elif action == ACTION_SKIPPED and not options.overwrite:
            planned = "输出副本"
        else:
            planned = self.get_action_label(action)

        return ImageFileInfo(
            file_path=abs_path,
            file_name=file_name,
            width=width,
            height=height,
            image_format=img_format,
            planned_action=planned,
        )

    def _resolve_target_format_and_path(
        self,
        source_path: str,
        source_format: str,
        options: ResizeOptionInfo,
    ) -> Tuple[str, str]:
        """
        解析最终保存的 Pillow 格式名与输出文件路径
        """
        abs_src = os.path.abspath(source_path)
        src_dir = os.path.dirname(abs_src)
        stem, src_ext = os.path.splitext(os.path.basename(abs_src))

        if options.output_format == FORMAT_PNG:
            target_format = "PNG"
            target_ext = ".png"
        else:
            ext_lower = src_ext.lower()
            ext_to_format = {
                ".png": "PNG",
                ".jpg": "JPEG",
                ".jpeg": "JPEG",
                ".webp": "WEBP",
                ".bmp": "BMP",
                ".tif": "TIFF",
                ".tiff": "TIFF",
                ".gif": "GIF",
            }
            target_format = ext_to_format.get(ext_lower, (source_format or "PNG").upper())
            target_ext = src_ext if src_ext else ".png"

        if options.overwrite:
            target_dir = src_dir
        else:
            out_cfg = options.output_dir_name.strip()
            target_dir = out_cfg if os.path.isabs(out_cfg) else os.path.join(src_dir, out_cfg)

        target_path = os.path.abspath(os.path.join(target_dir, f"{stem}{target_ext}"))
        return target_format, target_path

    def _normalize_image_mode(self, img: Image.Image, target_format: str) -> Image.Image:
        """
        根据目标格式规范化图片色彩模式，避免调色板透明损坏或 JPEG 透明通道报错
        """
        keep_alpha = target_format in ALPHA_CAPABLE_FORMATS
        has_alpha = (
            img.mode in ("RGBA", "LA", "PA")
            or (img.mode == "P" and "transparency" in img.info)
        )

        if keep_alpha:
            if has_alpha:
                return img.convert("RGBA")
            if img.mode in ("RGB", "RGBA"):
                return img
            return img.convert("RGBA")

        if has_alpha:
            rgba = img.convert("RGBA")
            background = Image.new("RGB", rgba.size, (255, 255, 255))
            background.paste(rgba, mask=rgba.split()[3])
            return background

        if img.mode != "RGB":
            return img.convert("RGB")
        return img

    def _resize_image_canvas(
        self,
        img: Image.Image,
        target_width: int,
        target_height: int,
        scale_mode: str,
        target_format: str,
    ) -> Image.Image:
        """
        按指定缩放模式将图片调整为精确的目标宽高（小了放大、大了缩小）
        """
        src_w, src_h = img.size
        if src_w == target_width and src_h == target_height:
            return img.copy()

        if scale_mode == MODE_STRETCH:
            return img.resize((target_width, target_height), self._resampling)

        if scale_mode == MODE_COVER:
            scale = max(target_width / src_w, target_height / src_h)
            scaled_w = max(target_width, int(round(src_w * scale)))
            scaled_h = max(target_height, int(round(src_h * scale)))
            resized = img.resize((scaled_w, scaled_h), self._resampling)
            left = max(0, (scaled_w - target_width) // 2)
            top = max(0, (scaled_h - target_height) // 2)
            return resized.crop((left, top, left + target_width, top + target_height))

        # 默认 MODE_CONTAIN：等比缩放（小图放大、大图缩小），非同比例时居中补边
        scale = min(target_width / src_w, target_height / src_h)
        scaled_w = max(1, min(target_width, int(round(src_w * scale))))
        scaled_h = max(1, min(target_height, int(round(src_h * scale))))
        resized = img.resize((scaled_w, scaled_h), self._resampling)

        if scaled_w == target_width and scaled_h == target_height:
            return resized

        if target_format in ALPHA_CAPABLE_FORMATS:
            canvas = Image.new("RGBA", (target_width, target_height), (0, 0, 0, 0))
            paste_img = resized if resized.mode == "RGBA" else resized.convert("RGBA")
            offset_x = (target_width - scaled_w) // 2
            offset_y = (target_height - scaled_h) // 2
            canvas.paste(paste_img, (offset_x, offset_y), paste_img)
            return canvas

        canvas = Image.new("RGB", (target_width, target_height), (255, 255, 255))
        paste_img = resized if resized.mode == "RGB" else resized.convert("RGB")
        offset_x = (target_width - scaled_w) // 2
        offset_y = (target_height - scaled_h) // 2
        canvas.paste(paste_img, (offset_x, offset_y))
        return canvas

    def _save_image_atomically(self, img: Image.Image, target_path: str, target_format: str) -> None:
        """
        采用同目录临时文件写入后原子替换的方式保存图片，避免覆盖失败损坏原图
        """
        target_dir = os.path.dirname(target_path)
        if target_dir:
            os.makedirs(target_dir, exist_ok=True)

        base_name = os.path.basename(target_path)
        stem, ext = os.path.splitext(base_name)
        temp_name = f".{stem}.{uuid.uuid4().hex[:8]}.tmp{ext}"
        temp_path = os.path.join(target_dir, temp_name)

        save_kwargs = {}
        if target_format == "PNG":
            save_kwargs["optimize"] = True
        elif target_format == "JPEG":
            save_kwargs["quality"] = 95
            save_kwargs["subsampling"] = 0
            if img.mode != "RGB":
                img = self._normalize_image_mode(img, "JPEG")
        elif target_format == "WEBP":
            save_kwargs["quality"] = 95
        elif target_format == "BMP":
            if img.mode != "RGB":
                img = self._normalize_image_mode(img, "BMP")

        try:
            img.save(temp_path, format=target_format, **save_kwargs)
            os.replace(temp_path, target_path)
        except Exception:
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass
            raise

    def resize_single_image(self, file_path: str, options: ResizeOptionInfo) -> ResizeItemResultInfo:
        """
        对单张图片执行分辨率调整并返回详细结果
        """
        abs_src = os.path.abspath(file_path)
        validation_error = self.validate_options(options)
        if validation_error:
            return ResizeItemResultInfo(
                source_path=abs_src,
                output_path=abs_src,
                action=ACTION_FAILED,
                message=validation_error,
            )

        if not os.path.isfile(abs_src):
            return ResizeItemResultInfo(
                source_path=abs_src,
                output_path=abs_src,
                action=ACTION_FAILED,
                message="文件不存在",
            )

        try:
            with Image.open(abs_src) as raw_img:
                source_format = (raw_img.format or "").upper()
                oriented_img = ImageOps.exif_transpose(raw_img)
                src_w, src_h = oriented_img.size
                target_format, target_path = self._resolve_target_format_and_path(abs_src, source_format, options)

                same_file = os.path.normcase(abs_src) == os.path.normcase(target_path)
                size_matched = src_w == options.target_width and src_h == options.target_height
                format_matched = (options.output_format == FORMAT_KEEP) or (source_format == target_format)

                if options.skip_matched and same_file and size_matched and format_matched:
                    return ResizeItemResultInfo(
                        source_path=abs_src,
                        output_path=target_path,
                        src_width=src_w,
                        src_height=src_h,
                        dst_width=src_w,
                        dst_height=src_h,
                        action=ACTION_SKIPPED,
                        message=f"已符合 {src_w}×{src_h}，已跳过",
                    )

                normalized = self._normalize_image_mode(oriented_img, target_format)
                output_img = self._resize_image_canvas(
                    normalized,
                    options.target_width,
                    options.target_height,
                    options.scale_mode,
                    target_format,
                )
                dst_w, dst_h = output_img.size
                self._save_image_atomically(output_img, target_path, target_format)
        except Exception as err:
            return ResizeItemResultInfo(
                source_path=abs_src,
                output_path=abs_src,
                action=ACTION_FAILED,
                message=f"处理失败：{err}",
            )

        action = self.classify_resize_action(src_w, src_h, dst_w, dst_h)
        if action == ACTION_SKIPPED:
            action = ACTION_RESIZED
            action_label = "已输出（尺寸未变）"
        else:
            action_label = self.get_action_label(action)
        return ResizeItemResultInfo(
            source_path=abs_src,
            output_path=target_path,
            src_width=src_w,
            src_height=src_h,
            dst_width=dst_w,
            dst_height=dst_h,
            action=action,
            message=f"{action_label}：{src_w}×{src_h} -> {dst_w}×{dst_h} ({target_format})",
        )

    def resize_batch(
        self,
        file_paths: List[str],
        options: ResizeOptionInfo,
        on_progress: Optional[Callable[[int, int, ResizeItemResultInfo], None]] = None,
    ) -> ResizeBatchSummaryInfo:
        """
        批量调整多张图片分辨率，支持逐项进度回调并返回汇总信息
        """
        summary = ResizeBatchSummaryInfo(total_count=len(file_paths))
        total = len(file_paths)

        for idx, file_path in enumerate(file_paths, start=1):
            result = self.resize_single_image(file_path, options)
            summary.results.append(result)

            if result.action == ACTION_UPSCALED:
                summary.upscaled_count += 1
            elif result.action == ACTION_DOWNSCALED:
                summary.downscaled_count += 1
            elif result.action == ACTION_RESIZED:
                summary.resized_count += 1
            elif result.action == ACTION_SKIPPED:
                summary.skipped_count += 1
            else:
                summary.failed_count += 1

            if on_progress is not None:
                on_progress(idx, total, result)

        return summary
