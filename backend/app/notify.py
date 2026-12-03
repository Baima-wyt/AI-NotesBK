"""可插拔推送通道：把「新题入库 / 模考完成」等事件推到微信（可选、异步）。

支持：
  - none：不推送
  - pushplus：PushPlus 公众号推送（pushplus.plus）
  - wecom：企业微信群机器人 webhook
推送失败绝不影响主流程：异步线程 + 超时 + 重试，异常全部吞掉并记日志。
"""
from __future__ import annotations

import json
import logging
import threading
import urllib.request

from . import config

log = logging.getLogger("examnotes.notify")


def notify(message: str, title: str = "备考笔记") -> bool:
    cfg = config.get_config()
    ntype = (cfg.get("notify_type") or "none").lower()
    token = cfg.get("notify_token") or ""
    if ntype in ("none", "", None) or not token:
        return False

    for attempt in range(2):
        try:
            if ntype == "pushplus":
                _post(
                    "https://www.pushplus.plus/send",
                    {"token": token, "title": title, "content": message},
                )
            elif ntype == "wecom":
                _post(token, {"msgtype": "text", "text": {"content": f"{title}\n{message}"}})
            else:
                return False
            return True
        except Exception as exc:  # noqa: BLE001
            if attempt == 1:
                log.warning("推送失败: %s", exc)
    return False


def notify_async(message: str, title: str = "备考笔记") -> None:
    """后台线程推送，不阻塞请求（AI 识别可能已耗时数秒）。"""
    cfg = config.get_config()
    if (cfg.get("notify_type") or "none") == "none":
        return

    def _run():
        notify(message, title)

    try:
        threading.Thread(target=_run, name="notify", daemon=True).start()
    except Exception:  # pragma: no cover
        pass


def _post(url: str, payload: dict):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(req, timeout=8) as resp:
        return resp.read()
