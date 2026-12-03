"""AI 配置自检工具：列出当前 Key 可用的模型，并可选做一次最小连通性测试。

用法：
    python tools/check_ai.py          # 只列模型（不产生模型调用费用）
    python tools/check_ai.py --test   # 额外各发一次 1 token 的文本/视觉请求（有极小费用）

依赖：requests、Pillow（已在 backend/requirements-dev.txt / requirements.txt 中）
不会打印 API Key，可安全贴出输出排查问题。
"""
from __future__ import annotations

import argparse
import base64
import io
import re
import sys
from pathlib import Path

# 允许直接 `python tools/check_ai.py` 运行（把项目根加入 sys.path）
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests

try:
    from PIL import Image, ImageDraw
except ImportError:  # pragma: no cover
    Image = None

from backend.app import config


def mask_key(key: str) -> str:
    if not key:
        return "(未配置)"
    return f"已配置（长度 {len(key)}，内容不显示）"


def list_models(base: str, key: str):
    try:
        resp = requests.get(
            base.rstrip("/") + "/models",
            headers={"Authorization": "Bearer " + key},
            timeout=30,
        )
    except requests.RequestException as exc:
        print("⚠️  无法访问 /models（部分服务商不提供该接口）：", exc)
        return None
    if resp.status_code != 200:
        print(f"⚠️  /models 返回 HTTP {resp.status_code}：{resp.text[:200]}")
        return None
    data = resp.json().get("data", [])
    ids = [m.get("id", "") for m in data if isinstance(m, dict)]
    print(f"✅ /models 可用，共 {len(ids)} 个模型")
    vision = [
        i for i in ids
        if re.search(r"(?i)vl|vision|omni|ocr|multimodal", i)
    ]
    if vision:
        print("👁  视觉/多模态候选：")
        for i in vision:
            print("   -", i)
    else:
        print("（未在列表中匹配到 vl/vision/omni/ocr 模型）")
    return ids


def test_text(base: str, key: str, model: str) -> bool:
    print(f"\n[文本模型] {model}")
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "只回复：OK"}],
        "max_tokens": 1,
        "temperature": 0,
    }
    try:
        resp = requests.post(
            base.rstrip("/") + "/chat/completions",
            headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
            json=payload,
            timeout=60,
        )
    except requests.RequestException as exc:
        print("  ❌ 请求失败：", exc)
        return False
    print(f"  HTTP {resp.status_code}")
    if resp.status_code == 200:
        print("  ✅ 可用 |", resp.json().get("usage"))
        return True
    print("  ❌", resp.text[:300])
    return False


def test_vision(base: str, key: str, model: str) -> bool:
    print(f"\n[视觉模型] {model}")
    if Image is None:
        print("  ⚠️  未安装 Pillow，跳过视觉测试")
        return False
    img = Image.new("RGB", (240, 100), (255, 255, 255))
    ImageDraw.Draw(img).text((12, 42), "1 + 1 = ?", fill=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    data_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    payload = {
        "model": model,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": "只输出 JSON：{\"ok\": true, \"text\": \"图片内容\"}"},
                {"type": "image_url", "image_url": {"url": data_url}},
            ],
        }],
        "temperature": 0,
        "max_tokens": 60,
        "response_format": {"type": "json_object"},
    }
    try:
        resp = requests.post(
            base.rstrip("/") + "/chat/completions",
            headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
            json=payload,
            timeout=90,
        )
    except requests.RequestException as exc:
        print("  ❌ 请求失败：", exc)
        return False
    print(f"  HTTP {resp.status_code}")
    if resp.status_code == 200:
        j = resp.json()
        print("  ✅ 可用 | 返回：", j["choices"][0]["message"]["content"][:160])
        print("  usage：", j.get("usage"))
        return True
    print("  ❌", resp.text[:400])
    return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--test", action="store_true", help="发送一次最小请求验证连通性")
    parser.add_argument("--models-only", action="store_true", help="只列模型")
    args = parser.parse_args()

    cfg = config.get_config()
    base = cfg["base_url"]
    key = cfg["api_key"]
    print("Base URL     :", base)
    print("视觉模型     :", cfg["model"])
    print("文本模型     :", cfg["text_model"])
    print("API Key      :", mask_key(key), f"(长度 {len(key)})")
    if not config.ai_configured(cfg):
        print("❌ 未配置可用的 EXAM_API_KEY")
        return 1

    ids = list_models(base, key)
    if ids:
        missing = [m for m in (cfg["model"], cfg["text_model"]) if m not in ids]
        if missing:
            print("⚠️  以下模型未出现在 /models 列表中（可能未开通或名称不准确）：", missing)

    if args.models_only or not args.test:
        print("\n提示：加上 --test 可做一次最小连通性测试（会产生极小费用）。")
        return 0

    ok_text = test_text(base, key, cfg["text_model"])
    ok_vision = test_vision(base, key, cfg["model"])
    print("\n结论：", "文本 ✅" if ok_text else "文本 ❌", "/", "视觉 ✅" if ok_vision else "视觉 ❌")
    return 0 if (ok_text and ok_vision) else 1


if __name__ == "__main__":
    sys.exit(main())
