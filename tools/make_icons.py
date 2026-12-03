"""生成 PWA 图标与 favicon（可重复执行）。

用法：python tools/make_icons.py
产物：frontend/icon-192.png / icon-512.png / icon-maskable-512.png / favicon.ico
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "frontend"
SIZE = 1024

FONT_CANDIDATES = [
    # Windows
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    # Linux（Debian/Ubuntu 常见路径）
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    # macOS
    "/System/Library/Fonts/PingFang.ttc",
]


def fc_match() -> str | None:
    """在 Linux/macOS 上让 fontconfig 找一个支持中文的字体（兜底探测）。"""
    try:
        out = subprocess.run(
            ["fc-match", "-f", "%{file}", "Noto Sans CJK SC:lang=zh"],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    path = (out.stdout or "").strip()
    return path if path and os.path.exists(path) else None


def load_font(size: int):
    candidates = list(FONT_CANDIDATES) + [fc_match() or ""]
    for path in candidates:
        if path and os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    print(
        "[警告] 未找到可显示中文的字体，图标文字会渲染成方块。"
        "Linux 安装：sudo apt install -y fonts-noto-cjk",
        file=sys.stderr,
    )
    return ImageFont.load_default()


def gradient(size: int) -> Image.Image:
    x = np.linspace(0, 1, size)
    y = np.linspace(0, 1, size)
    xx, yy = np.meshgrid(x, y)
    t = np.clip((xx * 0.65 + yy * 0.35), 0, 1)
    start = np.array([37, 99, 235], dtype=float)    # #2563eb
    end = np.array([34, 211, 238], dtype=float)     # #22d3ee
    arr = start[None, None, :] * (1 - t[:, :, None]) + end[None, None, :] * t[:, :, None]
    return Image.fromarray(arr.astype("uint8"), "RGB")


def rounded_mask(size: int, radius: int) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
    return mask


def glyph_layer(size: int, pad_ratio: float, bg: bool) -> Image.Image:
    """绘制「备」字 + 底部进度弧线，透明底。"""
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    font = load_font(int(size * (0.52 if bg else 0.5)))
    text = "备"
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    cx, cy = size / 2, size / 2
    draw.text((cx - tw / 2 - bbox[0], cy - th / 2 - bbox[1] - size * 0.02), text,
              font=font, fill=(255, 255, 255, 255))
    # 底部三条上升的弧线，暗示「进步 / 记忆曲线」
    base_y = size * 0.80
    for i, (w, alpha) in enumerate([(0.34, 120), (0.24, 170), (0.14, 225)]):
        half = size * w / 2
        draw.arc(
            [cx - half, base_y - size * 0.05, cx + half, base_y + size * 0.05],
            start=200, end=340,
            fill=(255, 255, 255, alpha),
            width=max(6, int(size * 0.018)),
        )
    return layer


def build(size: int, radius_ratio: float, bg: bool) -> Image.Image:
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    if bg:
        canvas.paste(gradient(size), (0, 0))
    else:
        # 透明底：使用渐变填充形状
        grad = gradient(size)
        mask = rounded_mask(size, int(size * radius_ratio))
        canvas.paste(grad, (0, 0), mask)
    canvas.alpha_composite(glyph_layer(size, 0.2, bg))
    return canvas


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    icon = build(SIZE, 0.22, False)
    icon.resize((512, 512), Image.LANCZOS).save(OUT / "icon-512.png", "PNG", optimize=True)
    icon.resize((192, 192), Image.LANCZOS).save(OUT / "icon-192.png", "PNG", optimize=True)
    # maskable：全出血 + 更大安全边距
    maskable = build(SIZE, 0.0, True)
    maskable.resize((512, 512), Image.LANCZOS).save(OUT / "icon-maskable-512.png", "PNG", optimize=True)
    # favicon：多尺寸 ico
    icon.resize((64, 64), Image.LANCZOS).save(
        OUT / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48), (64, 64)]
    )
    print("icons written to", OUT)


if __name__ == "__main__":
    main()
