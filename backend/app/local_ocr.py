"""本地 OCR 预筛引擎（降本核心）。

策略：
  1. RapidOCR（onnxruntime，轻量 CPU，懒加载）先在本地提取文字；
  2. 置信度高、无公式迹象 → 只把 OCR 文本交给便宜的文本模型结构化（成本约为视觉模型的 1/10）；
  3. 低置信度 / 文本过短 / 疑似数学公式 → 升级视觉大模型（保证质量）。
未安装 rapidocr 时优雅降级：全部走视觉模型（行为同旧版）。
"""
import re

_engine = None
_tried = False

# 常见数学/公式字符与 LaTeX 痕迹
_MATH_CHARS = set("∫∑∮√π±×÷≤≥≠∞∈∇∂⊕∠⊂⊃αβγδθλμφψωΩΣΠ")
_MATH_PATTERNS = [
    r"\^",           # 上标
    r"\\frac", r"\\sum", r"\\int", r"\\sqrt", r"\\lim", r"\\log",
    r"\)\^", r"\}\^", r"_\{", r"\\left", r"\\right",
]


def _get_engine():
    global _engine, _tried
    if not _tried:
        _tried = True
        try:
            from rapidocr_onnxruntime import RapidOCR
            _engine = RapidOCR()
        except Exception:
            _engine = None
    return _engine


def available() -> bool:
    return _get_engine() is not None


def extract(image_path: str) -> dict | None:
    """返回 {text, confidence, lines}；引擎不可用返回 None。"""
    engine = _get_engine()
    if engine is None:
        return None
    try:
        result, _ = engine(image_path)
    except Exception:
        return None
    if not result:
        return {"text": "", "confidence": 0.0, "lines": 0}
    texts = [r[1] for r in result]
    confs = [float(r[2]) for r in result]
    return {
        "text": "\n".join(texts),
        "confidence": sum(confs) / len(confs),
        "lines": len(texts),
    }


def looks_like_formula(text: str) -> bool:
    if not text:
        return False
    hits = sum(1 for ch in text if ch in _MATH_CHARS)
    for p in _MATH_PATTERNS:
        hits += len(re.findall(p, text))
    return hits >= 3


def should_use_vision(ocr: dict | None, min_conf: float = 0.85):
    """判定是否必须升级视觉大模型。返回 (use_vision, reason)。"""
    if ocr is None:
        return True, "local_ocr_unavailable"
    if ocr["confidence"] < min_conf:
        return True, f"low_confidence({ocr['confidence']:.2f})"
    if len(ocr["text"].strip()) < 30:
        return True, "text_too_short"
    if looks_like_formula(ocr["text"]):
        return True, "formula_detected"
    return False, "clean_text_uses_cheap_model"
