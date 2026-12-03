"""
Python 视觉识别微服务（方案中的 Python 部分）
由 Java 监视服务调用：接收图片路径，调用视觉大模型，把识别结果以 JSON 打印到 stdout。
依赖：openai（兼容接口，支持通义千问视觉 / 智谱 GLM-4V 等）。
"""
import sys
import json
import base64
from pathlib import Path
from openai import OpenAI

import prompts

CONFIG = Path(__file__).parent.parent / "config.json"


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit("usage: ocr_client.py <image_path>")
    img = Path(sys.argv[1])
    if not img.exists():
        sys.exit(f"图片不存在: {img}")

    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    client = OpenAI(api_key=cfg["api_key"], base_url=cfg.get("base_url"))

    b64 = base64.b64encode(img.read_bytes()).decode("utf-8")
    data_url = f"data:image/{img.suffix.lstrip('.')};base64,{b64}"

    resp = client.chat.completions.create(
        model=cfg["model"],
        messages=[{
            "role": "user",
            "content": [
                {"type": "text", "text": prompts.TRANSCRIBE_PROMPT},
                {"type": "image_url", "image_url": {"url": data_url}},
            ],
        }],
        temperature=0.2,
        response_format={"type": "json_object"},
    )
    # 仅输出 JSON，供 Java 端解析
    print(resp.choices[0].message.content, end="")


if __name__ == "__main__":
    main()
