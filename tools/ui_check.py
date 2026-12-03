"""浏览器端 UI 冒烟测试（Chrome DevTools Protocol）。

在真实无头 Chrome 中加载应用，逐页检查 DOM、截图并收集 JS 异常 / CSP 违规。
用于验证「前端不只是语法正确，而是真的能跑」。

依赖：requests、websocket-client（开发环境已有；CI 可 pip install）
用法：
    # 1) 先启动服务（mock 模式即可）
    python -m uvicorn backend.app.main:app --port 8000
    # 2) 运行
    python tools/ui_check.py --base http://127.0.0.1:8000 --out .testdata/ui

产物：<out>/*.png 截图 + 控制台摘要；退出码 0 表示全部通过。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import random
import shutil
import socket
import string
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests
import websocket

CHROME_CANDIDATES = [
    # Windows
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    # Linux（含 snap 安装）
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/snap/bin/chromium",
    "/opt/google/chrome/chrome",
    # macOS
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
]

VIEW = {"width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True}

INIT_SCRIPT = """
window.__errors = [];
window.__csp = [];
window.addEventListener('error', function (e) {
  window.__errors.push(String(e.message || e.error || 'unknown'));
});
window.addEventListener('unhandledrejection', function (e) {
  window.__errors.push('unhandledrejection: ' + String(e.reason));
});
document.addEventListener('securitypolicyviolation', function (e) {
  window.__csp.push(e.violatedDirective + ' :: ' + e.blockedURI);
});
"""


class CDP:
    def __init__(self, ws_url: str):
        self.ws = websocket.create_connection(ws_url, timeout=60)
        self.next_id = 0
        self.events: list[dict] = []

    def send(self, method: str, params: dict | None = None):
        self.next_id += 1
        self.ws.send(json.dumps({"id": self.next_id, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == self.next_id:
                if "error" in msg:
                    raise RuntimeError(f"{method} 失败: {msg['error']}")
                return msg.get("result", {})
            self.events.append(msg)

    def eval(self, expression: str, await_promise: bool = False):
        result = self.send(
            "Runtime.evaluate",
            {"expression": expression, "awaitPromise": await_promise, "returnByValue": True},
        )
        if result.get("exceptionDetails"):
            detail = result["exceptionDetails"]
            raise RuntimeError(f"页面脚本异常: {detail.get('text')} {detail.get('exception', {}).get('description', '')}")
        return result.get("result", {}).get("value")

    def wait_ready(self, timeout=15):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if self.eval("document.readyState") == "complete":
                    return
            except Exception:
                pass
            time.sleep(0.2)
        raise TimeoutError("页面加载超时")

    def screenshot(self, path: Path):
        data = self.send("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False})
        path.write_bytes(base64.b64decode(data["data"]))


def find_chrome() -> str | None:
    env = os.environ.get("CHROME_PATH")
    if env and Path(env).exists():
        return env
    for path in CHROME_CANDIDATES:
        if Path(path).exists():
            return path
    return None


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_json(url: str, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            r = requests.get(url, timeout=2)
            if r.status_code == 200:
                return r.json()
        except requests.RequestException:
            pass
        time.sleep(0.25)
    raise TimeoutError(url)


class Report:
    def __init__(self):
        self.passed = 0
        self.failed = 0

    def check(self, name: str, ok: bool, extra: str = ""):
        if ok:
            self.passed += 1
            print(f"  PASS  {name}")
        else:
            self.failed += 1
            print(f"  FAIL  {name}  {extra}")

    def summary(self):
        print(f"\n通过 {self.passed} 项，失败 {self.failed} 项")
        return 0 if self.failed == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--out", default=".testdata/ui")
    parser.add_argument("--chrome", default=None)
    args = parser.parse_args()

    base = args.base.rstrip("/")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    report = Report()

    chrome = args.chrome or find_chrome()
    if not chrome:
        print("未找到 Chrome/Edge，可用 --chrome 指定路径", file=sys.stderr)
        return 2

    # 通过 API 准备账号与数据（比在 UI 里点击注册更稳定）
    suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))
    username, password = f"ui_{suffix}", "uiPass1234"
    reg = requests.post(f"{base}/api/auth/register",
                        json={"username": username, "password": password, "invite_code": ""},
                        timeout=15)
    reg.raise_for_status()
    token = reg.json()["token"]
    is_admin = bool(reg.json().get("is_admin"))
    headers = {"Authorization": f"Bearer {token}"}

    for text in ("求函数 $f(x)=x^2$ 的导数，并求 $x=2$ 处的切线斜率。",
                 "计算 $\\int_0^1 x^2 dx$ 的值。"):
        requests.post(f"{base}/api/ingest/text", headers=headers, json={"text": text}, timeout=30)
    qs = requests.get(f"{base}/api/questions?limit=20", headers=headers, timeout=15).json()
    if qs.get("items"):
        requests.post(f"{base}/api/questions/bulk", headers=headers,
                      json={"ids": [q["id"] for q in qs["items"]], "action": "confirm"}, timeout=15)

    port = free_port()
    profile = tempfile.mkdtemp(prefix="examnotes-chrome-", dir=str(out.parent))
    proc = subprocess.Popen(
        [chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--no-first-run",
         "--no-default-browser-check", "--disable-crash-reporter", "--hide-scrollbars",
         "--mute-audio", f"--remote-debugging-port={port}",
         f"--user-data-dir={profile}", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    cdp = None
    try:
        targets = wait_json(f"http://127.0.0.1:{port}/json/list")
        page = next(t for t in targets if t["type"] == "page")
        cdp = CDP(page["webSocketDebuggerUrl"])
        cdp.send("Page.enable")
        cdp.send("Runtime.enable")
        cdp.send("Log.enable")
        cdp.send("Emulation.setDeviceMetricsOverride", VIEW)
        cdp.send("Page.addScriptToEvaluateOnNewDocument", {"source": INIT_SCRIPT})

        def nav(url, wait=1.2):
            cdp.send("Page.navigate", {"url": url})
            time.sleep(wait)
            cdp.wait_ready()
            time.sleep(0.4)

        print("\n=== 登录页 ===")
        nav(base + "/")
        cdp.screenshot(out / "01-login.png")
        report.check("登录表单渲染", bool(cdp.eval("!!document.querySelector('.auth-card')")))
        report.check("品牌与标题", "备考" in (cdp.eval("document.body.innerText") or ""))
        report.check("无 JS 异常", cdp.eval("window.__errors.length") == 0,
                     str(cdp.eval("window.__errors")))
        report.check("无 CSP 违规", cdp.eval("window.__csp.length") == 0,
                     str(cdp.eval("window.__csp")))

        print("\n=== 登录态与各页面 ===")
        cdp.eval(f"localStorage.setItem('exam_token', {json.dumps(token)})")
        nav(base + "/")
        report.check("自动恢复登录", cdp.eval("document.body.classList.contains('authed')"))
        report.check("底部导航可见", cdp.eval("getComputedStyle(document.querySelector('.tabbar')).display !== 'none'"))
        cdp.screenshot(out / "02-ingest.png")

        print("\n=== 前端提交文字录入 ===")
        cdp.eval("""
          (function(){
            var t = document.querySelector('#txt');
            t.value = 'UI 冒烟题目：求 $x^2$ 的导数';
            t.dispatchEvent(new Event('input', {bubbles:true}));
            document.querySelector('[data-act="submit-text"]').click();
          })()
        """)
        time.sleep(3.0)
        body_text = cdp.eval("document.body.innerText") or ""
        report.check("录入后草稿列表出现题目", "UI 冒烟题目" in body_text, body_text[:120])
        cdp.screenshot(out / "02b-ingest-draft.png")

        print("\n=== 图片上传交互（回归：点击无响应）===")
        report.check(
            "上传区为原生 label[for=file]",
            bool(cdp.eval(
                "(function(){var d=document.querySelector('#drop');"
                "return !!d && d.tagName==='LABEL' && d.getAttribute('for')==='file';})()"
            )),
        )
        # 用真实鼠标事件（带用户激活）点击，避免程序化 click() 被浏览器判定为无手势
        cdp.eval("""
          window.__inputClicked = 0;
          document.querySelector('#file').addEventListener('click', function(){ window.__inputClicked++; });
        """)
        rect = cdp.eval(
            "(function(){var r=document.querySelector('#drop').getBoundingClientRect();"
            "return {x:r.left+r.width/2, y:r.top+r.height/2};})()"
        )
        cdp.send("Page.setInterceptFileChooserDialog", {"enabled": True})
        for evt in ("mousePressed", "mouseReleased"):
            cdp.send("Input.dispatchMouseEvent", {
                "type": evt, "x": rect["x"], "y": rect["y"],
                "button": "left", "clickCount": 1,
            })
        time.sleep(0.8)
        report.check("点击上传区触发文件选择器", cdp.eval("window.__inputClicked") >= 1)
        cdp.send("Page.setInterceptFileChooserDialog", {"enabled": False})

        # 直接注入文件，验证「选择图片 → 上传 → 识别 → 草稿」全链路
        from PIL import Image

        img_path = out / "upload-test.png"
        Image.new("RGB", (320, 200), (255, 255, 255)).save(img_path, "PNG")
        doc = cdp.send("DOM.getDocument", {"depth": 1})
        node = cdp.send("DOM.querySelector", {
            "nodeId": doc["root"]["nodeId"], "selector": "#file"
        })
        cdp.send("DOM.setFileInputFiles", {
            "files": [str(img_path.resolve())], "nodeId": node["nodeId"]
        })
        time.sleep(1.2)
        if "upload-test" not in (cdp.eval("document.querySelector('#upStatus').innerText") or ""):
            cdp.eval("document.querySelector('#file').dispatchEvent(new Event('change', {bubbles:true}))")
        time.sleep(4.5)
        status_text = cdp.eval("document.querySelector('#upStatus').innerText") or ""
        report.check("选择图片后进入识别流程", ("upload-test" in status_text) or ("识别" in status_text), status_text[:120])
        report.check("识别完成后页面出现草稿", "识别" in (cdp.eval("document.body.innerText") or ""))
        report.check("上传过程无 JS 异常", len(cdp.eval("window.__errors") or []) == 0,
                     str(cdp.eval("window.__errors")))
        cdp.screenshot(out / "02c-upload.png")

        pages = [
            ("bank", "题库", "!!document.querySelector('#bankList')", "03-bank.png"),
            ("review", "复习", "!!document.querySelector('.q-stem') || !!document.querySelector('.empty')", "04-review.png"),
            ("exam", "模考", "!!document.querySelector('[data-act=\\'exam-start\\']')", "05-exam.png"),
            ("diagnose", "诊断", "!!document.querySelector('.ring') && !!document.querySelector('.heatmap')", "06-diagnose.png"),
            ("graph", "图谱", "!!document.querySelector('#graphCanvas') || !!document.querySelector('.empty')", "07-graph.png"),
        ]
        if is_admin:
            pages.append(("admin", "运营后台", "!!document.querySelector('.stat-grid')", "08-admin.png"))
        else:
            print("  SKIP  运营后台（当前用户非管理员，跳过）")
        for tab, label, expr, shot in pages:
            cdp.eval(f"location.hash = '#/{tab}'")
            time.sleep(1.6)
            ok = bool(cdp.eval(expr))
            report.check(f"{label}页渲染", ok)
            cdp.screenshot(out / shot)
            errs = cdp.eval("window.__errors") or []
            report.check(f"{label}页无 JS 异常", len(errs) == 0, str(errs))
            csp = cdp.eval("window.__csp") or []
            report.check(f"{label}页无 CSP 违规", len(csp) == 0, str(csp))

        print("\n=== 题库搜索交互 ===")
        cdp.eval("location.hash = '#/bank'")
        time.sleep(1.2)
        cdp.eval("""
          (function(){
            var i = document.querySelector('#bankSearch');
            i.value = '导数';
            i.dispatchEvent(new Event('input', {bubbles:true}));
          })()
        """)
        time.sleep(1.2)
        report.check("搜索后仍有结果", bool(cdp.eval("!!document.querySelector('#bankList .list-item')")))
        cdp.screenshot(out / "09-bank-search.png")

        print("\n=== 复习交互 ===")
        cdp.eval("location.hash = '#/review'")
        time.sleep(1.6)
        if cdp.eval("!!document.querySelector('[data-act=\\'reveal\\']')"):
            cdp.eval("document.querySelector('[data-act=\\'reveal\\']').click()")
            time.sleep(0.5)
            report.check("显示答案后出现评分按钮", bool(cdp.eval("!!document.querySelector('.grade-btn')")))
            cdp.screenshot(out / "10-review-answer.png")
        else:
            report.check("复习卡片存在（已清空也可）", True)

        print("\n=== 模考开始 ===")
        cdp.eval("location.hash = '#/exam'")
        time.sleep(1.6)
        if cdp.eval("!!document.querySelector('[data-act=\\'exam-start\\']')"):
            cdp.eval("document.querySelector('[data-act=\\'exam-start\\']').click()")
            time.sleep(2.2)
            report.check("模考答题界面", bool(cdp.eval("!!document.querySelector('#examTimer')")))
            report.check("题干渲染", bool(cdp.eval("!!document.querySelector('.q-stem')")))
            cdp.screenshot(out / "11-exam-active.png")

        print("\n=== 设置弹层 ===")
        cdp.eval("document.querySelector('#settingsBtn').click()")
        time.sleep(0.8)
        report.check("设置弹层打开", bool(cdp.eval("!!document.querySelector('.sheet-panel')")))
        report.check("包含数据导出", "Anki" in (cdp.eval("document.querySelector('.sheet-body').innerText") or ""))
        cdp.screenshot(out / "12-settings.png")

        print("\n=== 总览异常 ===")
        errs = cdp.eval("window.__errors") or []
        csp = cdp.eval("window.__csp") or []
        report.check("全程无 JS 异常", len(errs) == 0, str(errs))
        report.check("全程无 CSP 违规", len(csp) == 0, str(csp))
        logs = [e for e in cdp.events if e.get("method") == "Log.entryAdded"]
        bad = [e["params"]["entry"] for e in logs
               if e["params"]["entry"].get("level") in ("error", "warning")
               and "favicon" not in e["params"]["entry"].get("url", "")]
        report.check("浏览器日志无错误", len(bad) == 0, str(bad[:3]))

        # 清理测试账号（最后一个管理员受保护，无法自删时跳过）
        if not is_admin:
            try:
                requests.delete(f"{base}/api/me", headers=headers,
                                json={"password": password}, timeout=15)
            except requests.RequestException:
                pass

        return report.summary()
    finally:
        if cdp:
            try:
                cdp.ws.close()
            except Exception:
                pass
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(profile, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
