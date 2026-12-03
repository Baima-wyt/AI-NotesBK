"""数据导出：JSON（全量备份）/ Markdown（人类可读笔记）/ Anki CSV（闪卡迁移）。

商业化价值：
  - 用户可随时导出自己的数据（合规要求，也降低"被平台锁定"的顾虑）；
  - Anki CSV 可直接导入 Anki / 任意支持 CSV 的间隔重复工具。
"""
from __future__ import annotations

import csv
import io
import json
from datetime import datetime
from urllib.parse import quote


def json_export(data: dict) -> bytes:
    return json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")


def markdown_export(data: dict) -> bytes:
    """把题库导出为单篇 Markdown（按科目/知识点分组，含答案与解析）。"""
    user = data.get("user") or {}
    lines = [
        f"# {user.get('username', '我')} 的备考笔记",
        "",
        f"> 导出时间：{data.get('exported_at', '')} · 共 {len(data.get('questions', []))} 道题",
        "",
    ]
    questions = data.get("questions") or []
    groups: dict[str, list] = {}
    for q in questions:
        if q.get("status") == "deleted":
            continue
        groups.setdefault(q.get("subject") or "未分类", []).append(q)

    for subject, items in sorted(groups.items()):
        lines.append(f"## {subject}")
        lines.append("")
        for i, q in enumerate(items, 1):
            status = {"draft": "🟡草稿", "confirmed": "✅已确认"}.get(q.get("status"), "")
            lines.append(f"### {i}. {q.get('title') or ''}")
            meta = [
                f"题型：{q.get('qtype')}",
                f"难度：{q.get('difficulty')}",
                f"知识点：{'、'.join(q.get('knowledge_points') or []) or '未分类'}",
            ]
            if status:
                meta.append(status)
            lines.append(f"*{' · '.join(meta)}*")
            lines.append("")
            lines.append(str(q.get("stem") or ""))
            options = q.get("options") or []
            if options:
                lines.append("")
                lines.extend(f"- {opt}" for opt in options)
            if q.get("answer"):
                lines += ["", "**答案：**", "", str(q["answer"])]
            if q.get("analysis"):
                lines += ["", "**解析：**", "", str(q["analysis"])]
            lines += ["", "---", ""]
    return "\n".join(lines).encode("utf-8")


def anki_csv(data: dict) -> bytes:
    """Anki 兼容 CSV：正面,背面,标签（含 BOM，Excel/WPS 打开不乱码）。"""
    buf = io.StringIO()
    writer = csv.writer(buf, quoting=csv.QUOTE_ALL)
    questions = {q["id"]: q for q in data.get("questions") or []}
    kp_by_q = {q["id"]: (q.get("knowledge_points") or []) for q in questions.values()}
    for card in data.get("review_cards") or []:
        q = questions.get(card.get("question_id"))
        tags = " ".join(
            f"kp::{t.replace(' ', '_')}" for t in (kp_by_q.get(card.get("question_id")) or [])
        )
        if q:
            tags = f"{tags} subject::{str(q.get('subject') or '未分类').replace(' ', '_')}".strip()
        writer.writerow([card.get("front") or "", card.get("back") or "", tags])
    # 无卡片但已有答案的题也补一条，避免遗漏
    card_qids = {c.get("question_id") for c in data.get("review_cards") or []}
    for q in questions.values():
        if q["id"] in card_qids or not q.get("answer") or q.get("status") == "deleted":
            continue
        tags = " ".join(f"kp::{t.replace(' ', '_')}" for t in (q.get("knowledge_points") or []))
        writer.writerow([q.get("stem") or "", q.get("answer") or "", tags])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def questions_csv(data: dict) -> bytes:
    """题库明细 CSV（便于 Excel 复盘/教研分析）。"""
    buf = io.StringIO()
    fields = ["id", "subject", "qtype", "difficulty", "status", "stem", "options",
              "answer", "analysis", "knowledge_points", "created_at"]
    writer = csv.DictWriter(buf, fieldnames=fields, quoting=csv.QUOTE_ALL,
                            extrasaction="ignore")
    writer.writeheader()
    for q in data.get("questions") or []:
        row = {k: q.get(k, "") for k in fields}
        row["knowledge_points"] = "、".join(q.get("knowledge_points") or [])
        row["options"] = " | ".join(q.get("options") or [])
        writer.writerow(row)
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def suggested_filename(kind: str, username: str = "user") -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    ext = {"json": "json", "markdown": "md", "anki": "csv", "csv": "csv"}[kind]
    return f"examnotes-{username}-{stamp}.{ext}"


def content_disposition(kind: str, username: str = "user") -> str:
    """构造 Content-Disposition，兼容中文等非 latin-1 用户名。

    HTTP 头按 latin-1 编码，中文用户名直接拼进 filename="" 会在 Starlette
    响应阶段抛 UnicodeEncodeError（表现为导出接口 500）。这里同时给出
    ASCII 兜底名与 RFC 5987 的 filename*，各浏览器都能取到正确文件名。
    """
    name = suggested_filename(kind, username)
    ascii_name = name.encode("ascii", "replace").decode("ascii").replace('"', "")
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name, safe='')}"
