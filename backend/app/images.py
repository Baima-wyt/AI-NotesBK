"""图片上传管线：格式白名单校验 + 尺寸炸弹防护 + 压平/压缩 + 隐私清理。

安全要点：
  - 只按文件头（magic bytes）判断真实格式，不信任 Content-Type 与扩展名；
  - 限制总像素（默认 4000 万），防止解压炸弹；
  - 统一转成 RGB JPEG（去 EXIF/GPS 等隐私信息），既省带宽也省模型 token；
  - 文件名随机生成，存放于 uploads/{uid}/{yyyyMM}/，杜绝路径穿越与覆盖。
"""
from __future__ import annotations

import io
import os
import re
import uuid
from datetime import datetime
from pathlib import Path

try:
    from PIL import Image, ImageOps, UnidentifiedImageError
    PIL_OK = True
except Exception:  # pragma: no cover - Pillow 缺失时退化为原图直存
    Image = None
    ImageOps = None
    UnidentifiedImageError = Exception
    PIL_OK = False

EXT_MIME = {
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "gif": "image/gif",
    "bmp": "image/bmp",
}

_MAGIC = [
    (b"\xff\xd8\xff", "jpeg"),
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"GIF87a", "gif"),
    (b"GIF89a", "gif"),
    (b"BM", "bmp"),
]


class ImageError(ValueError):
    """用户可读的图片校验错误。"""


def sniff(data: bytes) -> str | None:
    """根据文件头识别真实图片格式，非图片返回 None。"""
    if not data:
        return None
    for magic, fmt in _MAGIC:
        if data.startswith(magic):
            return fmt
    if len(data) > 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def normalize(data: bytes, max_pixels: int = 40_000_000, max_side: int = 1800):
    """校验并归一化图片。

    返回 (bytes, ext, width, height)。ext 为 "jpeg"。
    非图片 / 损坏 / 过大时抛 ImageError。
    """
    fmt = sniff(data)
    if not fmt:
        raise ImageError("不支持的文件格式，请上传 JPG / PNG / WEBP / GIF / BMP 图片")
    if not PIL_OK:
        return data, "jpeg" if fmt == "jpeg" else fmt, 0, 0
    try:
        with Image.open(io.BytesIO(data)) as probe:
            # 先读尺寸再解码，避免大图在 load() 阶段占用巨量内存
            width, height = probe.size
            if width * height > max_pixels:
                raise ImageError(f"图片分辨率过高（{width}×{height}），请压缩后再上传")
            if width < 40 or height < 40:
                raise ImageError("图片尺寸过小，无法识别")
            probe.load()
            img = ImageOps.exif_transpose(probe)
            if img.mode in ("RGBA", "LA", "P"):
                # 透明背景压成白底，避免转 JPEG 变黑
                rgba = img.convert("RGBA")
                background = Image.new("RGB", rgba.size, (255, 255, 255))
                background.paste(rgba, mask=rgba.split()[-1])
                img = background
            else:
                img = img.convert("RGB")
            if max(img.size) > int(max_side):
                ratio = int(max_side) / float(max(img.size))
                new_size = (max(1, int(img.width * ratio)), max(1, int(img.height * ratio)))
                img = img.resize(new_size, Image.LANCZOS)
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=86, optimize=True, progressive=True)
            return out.getvalue(), "jpeg", img.width, img.height
    except ImageError:
        raise
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ImageError("图片已损坏或无法解析，请重新截图") from exc


def save_bytes(data: bytes, user_id: int, upload_dir: str) -> tuple[str, int]:
    """把（已归一化的）图片写入磁盘，返回 (相对路径, 字节数)。"""
    sub = datetime.now().strftime("%Y%m")
    folder = Path(upload_dir) / f"u{int(user_id)}" / sub
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}.jpg"
    path = folder / name
    path.write_bytes(data)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return str(Path(f"u{int(user_id)}") / sub / name).replace("\\", "/"), len(data)


_WIN_ABS_RE = re.compile(r"^[A-Za-z]:[\\/]")


def to_relative(image_path: str | None) -> str:
    """把库里可能存在的历史路径统一收敛为 uploads/ 下的相对路径。

    旧库（Windows 上采集的数据）可能存过 ``C:\\...\\uploads\\u1\\202612\\x.jpg``。
    这种路径搬到 Linux 后 ``Path.is_absolute()`` 会判为相对路径，拼到
    upload_dir 下必然 404；这里剥成 ``u1/202612/x.jpg``，让图片跨平台可读。
    """
    raw = str(image_path or "").strip()
    if not raw:
        return ""
    if raw.lower().startswith("file://"):
        raw = raw[7:]
    raw = raw.replace("\\", "/")
    if not _WIN_ABS_RE.match(raw):
        return raw
    marker = "/uploads/"
    idx = raw.lower().find(marker)
    if idx >= 0:
        return raw[idx + len(marker):]
    parts = [seg for seg in raw.split("/") if seg and seg not in (".", "..")]
    # 没有 uploads 段时按 uID/YYYYMM/文件名 三段兜底；长度不足视为不可用
    return "/".join(parts[-3:]) if len(parts) >= 3 else ""


def resolve(upload_dir: str, image_path: str | None) -> Path | None:
    """把库里存的路径还原为绝对路径（兼容旧库的绝对路径与 Windows 路径）。

    无论绝对还是相对路径，都必须落在 upload_dir 之内，防止数据库里的
    异常路径被用来读取服务器上的任意文件（路径穿越 / 越权读取）。
    """
    rel = to_relative(image_path)
    if not rel:
        return None
    root = Path(upload_dir).resolve()
    p = Path(rel)
    try:
        candidate = p.resolve() if p.is_absolute() else (root / p).resolve()
        candidate.relative_to(root)
    except (OSError, ValueError):
        return None
    return candidate if candidate.is_file() else None


def remove(upload_dir: str, image_path: str | None) -> None:
    path = resolve(upload_dir, image_path)
    if not path:
        return
    try:
        os.chmod(path, 0o600)
        path.unlink()
    except OSError:
        pass


def cleanup_user_dir(upload_dir: str, user_id: int) -> None:
    """注销账号时清理该用户的上传目录。"""
    import shutil

    target = Path(upload_dir) / f"u{int(user_id)}"
    try:
        if target.exists():
            shutil.rmtree(target)
    except OSError:
        pass
