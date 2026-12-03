"""archive.py - 半自动确认后的归档工具（Java+Python 方案收尾环节）

用户在 Obsidian 确认 00-Inbox/ 下的草稿后，运行本命令把它归档：
  1. 按 frontmatter 的 subject 移到 10-试卷/<科目>/；
  2. 为每个 knowledge_point 在 20-知识点/<科目>/<知识点>.md 建/补笔记（按科目分层）；
  3. 按 config.kp_aliases 合并同名知识点（如「求导」→「导数」），避免重复笔记；
  4. 在知识点笔记中回链本题，并维护 20-知识点/<科目>.md 总览，形成双向链接网络；
  5. （可选）经 Wechatian 的 outbox 把整理结果推回微信（见 config.wechat_notify）。

用法：
  python archive.py <草稿md路径>
  python archive.py --all        # 归档 00-Inbox 下全部草稿
"""
import sys
import re
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).parent.parent
FRONT_RE = re.compile(r"^---\n(.*?)\n---\n", re.DOTALL)


def load_cfg() -> dict:
    return json.loads((ROOT / "config.json").read_text(encoding="utf-8"))


def load_vault() -> Path:
    vault = Path(load_cfg()["vault_path"]).expanduser()
    if not vault.is_absolute():
        # 相对路径统一相对项目根解析，避免依赖当前工作目录（Windows/Linux 行为一致）
        vault = (ROOT / vault).resolve()
    return vault


def parse_front(text):
    m = FRONT_RE.match(text)
    meta = {}
    if not m:
        return meta, text
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta, text[m.end():]


def parse_list(s):
    s = (s or "").strip().strip("[]")
    return [x.strip() for x in s.split(",") if x.strip()] if s else []


def normalize_kp(name, cfg):
    """清洗 + 别名合并，实现知识点去重。"""
    n = name.strip()
    n = re.sub(r"\s+", " ", n)
    n = n.strip("[]（）()【】\"' ")
    aliases = cfg.get("kp_aliases") or {}
    return aliases.get(n, n)


def ensure_kp_note(vault, subject, kp):
    d = vault / "20-知识点" / subject
    d.mkdir(parents=True, exist_ok=True)
    note = d / f"{kp}.md"
    if note.exists():
        return note
    tpl = vault / "templates" / "知识点模板.md"
    content = tpl.read_text(encoding="utf-8") if tpl.exists() else "# {{name}}\n"
    content = content.replace("{{知识点名称}}", kp).replace("{{name}}", kp)
    content = content.replace("[[ ]]", "")
    note.write_text(content, encoding="utf-8")
    return note


def ensure_link_in_section(note, section, link):
    """确保笔记的某 section 下存在 [[link]] 条目（去重）。"""
    text = note.read_text(encoding="utf-8") if note.exists() else f"# {note.stem}\n"
    target = f"[[{link}]]"
    if target in text:
        return
    if f"## {section}" in text:
        text = text.rstrip() + f"\n- {target}\n"
    else:
        text = text.rstrip() + f"\n\n## {section}\n- {target}\n"
    note.write_text(text, encoding="utf-8")


def append_backlink(note, title):
    ensure_link_in_section(note, "相关题源", title)


def ensure_subject_hub(vault, subject, kps):
    hub = vault / "20-知识点" / f"{subject}.md"
    for kp in kps:
        ensure_link_in_section(hub, "知识点", kp)


def archive_one(draft, vault, cfg):
    text = draft.read_text(encoding="utf-8")
    meta, _ = parse_front(text)
    tags = parse_list(meta.get("tags", ""))
    subject = meta.get("subject") or (tags[0] if tags else "未分类")
    raw_kps = parse_list(meta.get("knowledge_points", ""))

    # 去重 + 别名合并
    kps = []
    seen = set()
    for rk in raw_kps:
        nk = normalize_kp(rk, cfg)
        if nk and nk not in seen:
            seen.add(nk)
            kps.append(nk)

    dest_dir = vault / "10-试卷" / subject
    dest_dir.mkdir(parents=True, exist_ok=True)
    title = draft.stem
    shutil.move(str(draft), str(dest_dir / draft.name))

    for kp in kps:
        append_backlink(ensure_kp_note(vault, subject, kp), title)
    ensure_subject_hub(vault, subject, kps)

    print(f"[归档] {draft.name} -> 10-试卷/{subject}/  (知识点: {', '.join(kps) or '无'})")
    return f"✅ {title} → {subject}/（知识点：{', '.join(kps) or '无'}）"


def main():
    cfg = load_cfg()
    vault = load_vault()
    args = sys.argv[1:]
    if not args or args[0] == "--all":
        inbox = vault / "00-Inbox"
        drafts = sorted(inbox.glob("*.md"))
        if not drafts:
            print("00-Inbox 下没有待归档草稿。")
            return
        results = [archive_one(d, vault, cfg) for d in drafts]
    else:
        results = []
        for a in args:
            p = Path(a)
            if not p.is_absolute():
                p = vault / "00-Inbox" / a
            results.append(archive_one(p, vault, cfg))

    if results:
        try:
            from notify import notify
            if notify("\n".join(results)):
                print("[微信] 已通过 Wechatian 推送整理确认到微信")
        except Exception as e:
            print(f"[提示] 微信通知未发送: {e}")


if __name__ == "__main__":
    main()
