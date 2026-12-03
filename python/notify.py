"""notify.py - 通过 Wechatian 的 outbox 向微信回送确认消息

Wechatian（Obsidian 插件，走微信官方 ilink/ClawBot）会定时扫描仓库的 outbox/
目录，把其中的 .md / 图片作为微信消息发出。本项目在归档后调用本模块，
把整理结果推回微信，形成「微信发题 → Obsidian 整理 → 微信确认」闭环。
"""
import json
import time
from pathlib import Path

ROOT = Path(__file__).parent.parent


def load_cfg() -> dict:
    return json.loads((ROOT / "config.json").read_text(encoding="utf-8"))


def notify(message: str) -> bool:
    """把消息写入 outbox/，交由 Wechatian 推送到微信。返回是否写入。"""
    cfg = load_cfg()
    if not cfg.get("wechat_notify", False):
        return False
    vault = Path(cfg["vault_path"]).expanduser()
    if not vault.is_absolute():
        # 相对路径统一相对项目根解析，避免依赖当前工作目录（Windows/Linux 行为一致）
        vault = (ROOT / vault).resolve()
    outbox = vault / cfg.get("outbox_dir", "outbox")
    outbox.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S")
    (outbox / f"{ts}-确认.md").write_text(message, encoding="utf-8")
    return True


if __name__ == "__main__":
    import sys
    msg = sys.argv[1] if len(sys.argv) > 1 else "测试消息"
    print("已写入 outbox" if notify(msg) else "wechat_notify 未开启")
