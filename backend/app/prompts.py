"""AI 提示词：把截图/文本整理为结构化题目 JSON。

模板使用 ``{{KEY}}`` 占位符单次渲染，**不使用 str.format**
——因为题干/解析里常含 LaTeX 花括号（如 ``\\frac{1}{2}``），
str.format 会把它当占位符并抛 KeyError，导致录题直接失败。
"""

import re

_COMMON_RULES = """通用要求：
1. 公式必须用 LaTeX：行内 $...$，独立公式 $$...$$；不要输出 Unicode 伪公式。
2. knowledge_points 用简短名词（如「导数」「虚拟语气」「电磁感应」），2-4 个，便于聚类。
3. sr_cards 提炼 1-3 张核心闪卡，覆盖易错点；q 单行，a 可多行。
4. answer 必须给出可核对的最终答案；不确定时给出最可能的答案并在 analysis 中说明。
5. 不要编造图片中不存在的题目；看不清的内容不要猜。
6. 只输出 JSON 对象，不要 Markdown 围栏、不要任何解释性文字。"""

INGEST_PROMPT = """你是一位专业的备考笔记助手。请识别这张试卷/题目图片，把其中**所有清晰可读的题目**整理成结构化 JSON。

输出 JSON 结构：
{
  "subject": "科目名称，如 数学 / 英语 / 物理 / 法律 / 计算机",
  "questions": [
    {
      "qtype": "choice | fill | essay",
      "stem": "题干完整文本（保留题号，如「3. 已知函数...」）",
      "options": ["A. 选项一", "B. 选项二"],
      "answer": "正确答案",
      "analysis": "解题思路与解析",
      "difficulty": 1,
      "knowledge_points": ["知识点1", "知识点2"],
      "sr_cards": [{"q": "用于间隔重复的提问", "a": "对应答案或要点"}]
    }
  ]
}

字段说明：
- 一张图最多输出 10 道题，按从上到下顺序；识别不清的整题跳过，不要输出空题。
- 选择题 options 给完整选项文本（含 A./B. 前缀）；非选择题给空数组 []。
- difficulty 为 1-5 的整数（1 最简单，5 最难）。
""" + _COMMON_RULES

TEXT_PROMPT = """你是一位备考笔记助手。请把下面这段用户整理的错题/知识点文本，整理成结构化 JSON。

用户输入：
{{TEXT}}

输出 JSON 结构（若文本包含多道题，请拆成多条放入 questions）：
{
  "subject": "科目",
  "questions": [
    {
      "qtype": "choice | fill | essay",
      "stem": "题干",
      "options": ["A. ...", "B. ..."],
      "answer": "答案",
      "analysis": "解析",
      "difficulty": 3,
      "knowledge_points": ["知识点"],
      "sr_cards": [{"q": "...", "a": "..."}]
    }
  ]
}
""" + _COMMON_RULES + """
7. 如果输入只是零散知识点而非题目，可以将知识点转写成一道「问答型」essay 题，stem 用「请解释/请说明……」表达。"""

VARIANTS_PROMPT = """你是一位经验丰富的命题老师。请围绕下面这道原题，创作 {{N}} 道「举一反三」变式题，帮助学生巩固同一知识点。

【原题】
{{STEM}}

【原题答案】{{ANSWER}}
【原题解析】{{ANALYSIS}}
【核心知识点】{{KPS}}

要求：
1. 每道变式题必须考查相同的核心知识点，但情境、数字、角度或提问方式要有实质变化，不得与原题雷同。
2. 难度与原题相近（可有一道略难），答案必须准确，解析说明解题关键步骤。
3. 题型与原题保持一致（选择题给 4 个选项；填空/解答题给完整题干）。
4. 数学公式用 LaTeX：行内 $...$，独立公式 $$...$$。
5. 只输出一个 JSON 对象，不要任何额外文字。

JSON 结构：
{
  "variants": [
    {"qtype": "choice | fill | essay",
     "stem": "题干",
     "options": ["A. ...", "B. ..."],
     "answer": "答案",
     "analysis": "解析",
     "difficulty": 1}
  ]
}"""

ESSAY_GRADE_PROMPT = """你是一位严谨的阅卷老师。请批改下面这道主观题，判断学生作答与参考答案的等价程度。

【题目】
{{STEM}}

【参考答案】
{{ANSWER}}

【评分要点/解析】
{{ANALYSIS}}

【学生作答】
{{RESPONSE}}

请只输出 JSON：
{
  "score": 0.0,
  "verdict": "正确 | 部分正确 | 错误 | 空答",
  "feedback": "一句到两句话点评，指出关键错误或缺失步骤",
  "missing_points": ["遗漏的要点"]
}
其中 score 为 0~1 的浮点数：1=完全正确，0.6~0.9=思路正确但有小错/漏步，0.1~0.5=方向对但未完成，0=错误。"""


_PLACEHOLDER = re.compile(r"\{\{([A-Za-z0-9_]+)\}\}")


def render(template: str, **kwargs) -> str:
    """安全渲染：只替换显式占位符，绝不解析正文里的花括号。

    单次正则替换（而不是逐个 replace），因此用户内容里即使包含
    ``{{ANSWER}}`` 之类的字样，也不会被二次替换成别的字段。
    """
    values: dict[str, object] = {}
    for key, value in kwargs.items():
        values[key] = value
        values[key.upper()] = value

    def _sub(match: re.Match) -> str:
        key = match.group(1)
        if key in values:
            return str(values[key])
        if key.upper() in values:
            return str(values[key.upper()])
        return match.group(0)

    return _PLACEHOLDER.sub(_sub, template)
