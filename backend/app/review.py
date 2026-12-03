"""自适应间隔重复引擎（SM-2 变体）。

grade 取值 0..5（0=完全不记得，5=完美回忆）。
返回更新后的 (ease, interval, repetitions, lapses, due_str)。

工程化改进：
  - interval 上限 365 天、ease 限制在 1.3~3.2，避免长期使用后间隔爆炸；
  - 间隔 > 10 天时加入 ±5% 抖动，避免同批卡片永远同一天到期；
  - 4 次以上遗忘视为"顽固卡"（leech），间隔压回 1~3 天强制巩固；
  - 输出格式统一为 ``YYYY-MM-DD HH:MM:SS``（与 SQLite localtime 可直接比较）。
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta

MAX_INTERVAL = 365.0
MIN_EASE = 1.3
MAX_EASE = 3.2
LEECH_LAPSES = 4


def _due(interval_days: float) -> str:
    # 间隔不足一天时按次日同一时间到期（避免当天反复出现）
    days = max(1.0, float(interval_days))
    return (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")


def schedule(grade: int, ease: float, interval: float, repetitions: int, lapses: int,
             fuzz: bool = True):
    """SM-2 排程。返回 (ease, interval, repetitions, lapses, due)。"""
    grade = max(0, min(5, int(grade)))
    ease = float(ease or 2.5)
    interval = float(interval or 0)
    repetitions = int(repetitions or 0)
    lapses = int(lapses or 0)

    if grade < 3:
        # 遗忘：重置重复计数，1 天后重来，降低难度因子
        repetitions = 0
        interval = 1.0
        ease = max(MIN_EASE, ease - 0.2)
        lapses += 1
    else:
        if repetitions == 0:
            interval = 1.0
        elif repetitions == 1:
            interval = 6.0
        else:
            interval = max(1.0, round(interval * ease))
        repetitions += 1
        # SM-2 难度因子更新公式
        ease = ease + (0.1 - (5 - grade) * (0.08 + (5 - grade) * 0.02))
        ease = max(MIN_EASE, min(MAX_EASE, ease))
        if interval > 10 and fuzz:
            interval = interval * random.uniform(0.95, 1.05)
        # 顽固卡：连续遗忘过多次，强制短期巩固
        if lapses >= LEECH_LAPSES:
            interval = min(interval, 3.0)
        interval = min(MAX_INTERVAL, interval)

    return round(ease, 3), round(float(interval), 2), repetitions, lapses, _due(interval)


def preview(ease: float, interval: float, repetitions: int, lapses: int) -> dict:
    """给复习按钮显示"下次间隔"提示，不落库。"""
    out = {}
    for g in range(0, 6):
        _, days, _, _, _ = schedule(g, ease, interval, repetitions, lapses, fuzz=False)
        out[g] = days
    return out


def humanize(days: float) -> str:
    days = float(days or 0)
    if days < 1:
        return "<1 天"
    if days < 30:
        return f"{round(days)} 天"
    if days < 365:
        return f"{round(days / 30, 1)} 个月"
    return f"{round(days / 365, 1)} 年"
