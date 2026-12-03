/* ==========================================================================
 * 备考 AI 笔记 · 移动端 H5 前端（原生 JS，零构建，可离线 PWA）
 *
 * 结构：工具层 → API 层 → 通用组件（toast/dialog/sheet）→ 各页面视图 → 启动
 * 约束：不使用内联事件（CSP 要求），统一用 data-act 事件委托。
 * ========================================================================== */
(function () {
  "use strict";

  // ---------------------------------------------------------------- 基础
  const TOKEN_KEY = "exam_token";
  const THEME_KEY = "exam_theme";
  const ADMIN_STORE = "exam_admin_tab";
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const view = $("#view");
  const esc = (s) => (window.MathLite ? MathLite.esc(s) : String(s == null ? "" : s)
    .replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])));
  const rich = (s) => (window.MathLite ? MathLite.rich(s) : esc(s));
  const plain = (s, n) => (window.MathLite ? MathLite.plain(s, n) : String(s == null ? "" : s).slice(0, n || 9999));

  const state = {
    token: localStorage.getItem(TOKEN_KEY) || "",
    me: null,
    stats: null,
    config: null,
    tab: "ingest",
    bank: { subject: "", kp: null, status: "", q: "", items: [], total: 0, offset: 0, loading: false },
    review: { queue: [], revealed: false, preview: null, lastCard: null },
    exam: {
      setup: { n: 10, mode: "weak", limit: 600 },
      session: null, questions: [], idx: 0, answers: {}, startedAt: 0,
      limit: 0, expiresAt: 0, timer: null, result: null, submitted: false, autoSubmitted: false,
    },
    admin: { tab: localStorage.getItem(ADMIN_STORE) || "overview", users: [], settings: null, audit: [] },
    theme: localStorage.getItem(THEME_KEY) || "auto",
    online: navigator.onLine,
  };

  const imgCache = new Map();

  // ---------------------------------------------------------------- 工具函数
  function parseDate(s) {
    if (!s) return null;
    const d = new Date(String(s).replace(" ", "T"));
    return isNaN(d.getTime()) ? null : d;
  }
  function pad(n) { return String(n).padStart(2, "0"); }
  function fmtDate(s, withTime) {
    const d = parseDate(s);
    if (!d) return esc(s || "");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}` +
      (withTime === false ? "" : ` ${pad(d.getHours())}:${pad(d.getMinutes())}`);
  }
  function relTime(s) {
    const d = parseDate(s);
    if (!d) return "";
    const diff = (Date.now() - d.getTime()) / 1000;
    if (diff < 60) return "刚刚";
    if (diff < 3600) return Math.floor(diff / 60) + " 分钟前";
    if (diff < 86400) return Math.floor(diff / 3600) + " 小时前";
    if (diff < 86400 * 7) return Math.floor(diff / 86400) + " 天前";
    return fmtDate(s, false);
  }
  function fmtClock(sec) {
    sec = Math.max(0, Math.floor(sec));
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
  }
  function quotaText(n, limit) {
    if (n == null) return "-";
    if (Number(n) >= 100000 || (limit != null && Number(limit) >= 100000)) return "不限";
    return String(n);
  }
  function debounce(fn, ms) {
    let t;
    return function () {
      const args = arguments;
      clearTimeout(t);
      t = setTimeout(() => fn.apply(null, args), ms);
    };
  }
  function barLabeled(label, pct, cls) {
    const p = Math.max(0, Math.min(100, Math.round(pct)));
    return `<div class="bar-row"><div class="bar-label"><span>${esc(label)}</span><span class="muted">${p}%</span></div>` +
      `<div class="bar"><i class="${cls || ""}" style="width:${p}%"></i></div></div>`;
  }
  function ring(pct, num, unit) {
    const p = Math.max(0, Math.min(100, Number(pct) || 0));
    return `<div class="ring" style="--p:${p}"><div class="ring-inner"><div class="ring-num">${esc(num)}</div>` +
      `<div class="ring-unit">${esc(unit || "")}</div></div></div>`;
  }
  function skillColor(m, palette) {
    if (m == null) return palette.muted;
    if (m >= 0.8) return palette.ok;
    if (m >= 0.6) return palette.primary;
    return palette.bad;
  }

  // ---------------------------------------------------------------- API
  class ApiError extends Error {
    constructor(message, status) { super(message); this.status = status; }
  }

  async function api(path, opts) {
    opts = opts || {};
    const ctrl = new AbortController();
    const timeout = opts.timeout || 120000;
    const timer = setTimeout(() => ctrl.abort(), timeout);
    const headers = {};
    if (state.token) headers.Authorization = "Bearer " + state.token;
    let body;
    if (opts.form) body = opts.form;
    else if (opts.body !== undefined) {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(opts.body);
    }
    let res;
    try {
      res = await fetch(path, { method: opts.method || "GET", headers, body, signal: ctrl.signal });
    } catch (err) {
      clearTimeout(timer);
      throw new ApiError(err.name === "AbortError" ? "请求超时，请稍后重试" : "网络异常，请检查连接", 0);
    }
    clearTimeout(timer);
    if (res.status === 401) {
      setToken("");
      renderAuth();
      throw new ApiError("登录已过期，请重新登录", 401);
    }
    if (!res.ok) {
      let msg = "请求失败（" + res.status + "）";
      try {
        const data = await res.json();
        if (data && data.detail) msg = data.detail;
      } catch (e) { /* 非 JSON 错误 */ }
      throw new ApiError(msg, res.status);
    }
    if (opts.raw) return res;
    if (res.status === 204) return null;
    const ct = res.headers.get("content-type") || "";
    return ct.indexOf("application/json") >= 0 ? res.json() : res.text();
  }
  const apiPost = (p, body, extra) => api(p, Object.assign({ method: "POST", body }, extra || {}));

  // ---------------------------------------------------------------- 组件
  let toastTimer = null;
  function toast(msg, type) {
    const el = $("#toast");
    el.textContent = msg;
    el.className = "toast show" + (type ? " " + type : "");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.className = "toast"; }, 2400);
  }

  function closeSheet() {
    $("#sheetRoot").innerHTML = "";
    document.body.classList.remove("locked");
  }

  function openSheet(title, html) {
    const root = $("#sheetRoot");
    root.innerHTML =
      '<div class="sheet"><div class="sheet-backdrop" data-close="1"></div>' +
      '<div class="sheet-panel"><div class="sheet-head"><div class="sheet-title">' + esc(title) +
      '</div><button class="sheet-close" data-close="1" aria-label="关闭">✕</button></div>' +
      '<div class="sheet-body">' + html + "</div></div></div>";
    document.body.classList.add("locked");
    $$("[data-close]", root).forEach((el) => { el.onclick = closeSheet; });
    return root;
  }

  function dialog(opts) {
    return new Promise((resolve) => {
      const root = $("#dialogRoot");
      const danger = !!opts.danger;
      root.innerHTML =
        '<div class="dialog"><div class="sheet-backdrop" data-dismiss="1"></div>' +
        '<div class="dialog-box" role="dialog" aria-modal="true"><h3>' + esc(opts.title || "确认") + "</h3>" +
        (opts.message ? "<p>" + esc(opts.message) + "</p>" : "") +
        (opts.input ? '<div class="field"><input type="text" id="dlgInput" placeholder="' +
          esc(opts.placeholder || "") + '" value="' + esc(opts.value || "") + '"></div>' : "") +
        '<div class="dialog-actions"><button class="btn ghost" data-dismiss="1">' +
        esc(opts.cancelText || "取消") + '</button><button class="btn ' + (danger ? "danger" : "") +
        '" id="dlgOk">' + esc(opts.confirmText || "确定") + "</button></div></div></div>";
      document.body.classList.add("locked");
      const done = (val) => {
        root.innerHTML = "";
        document.body.classList.remove("locked");
        resolve(val);
      };
      $$("[data-dismiss]", root).forEach((el) => { el.onclick = () => done(opts.input ? null : false); });
      $("#dlgOk", root).onclick = () => done(opts.input ? ($("#dlgInput", root).value || "").trim() : true);
      if (opts.input) {
        const input = $("#dlgInput", root);
        input.focus();
        input.onkeydown = (e) => { if (e.key === "Enter") done(input.value.trim()); };
      }
      const onKey = (e) => {
        if (e.key === "Escape") { document.removeEventListener("keydown", onKey); done(opts.input ? null : false); }
      };
      document.addEventListener("keydown", onKey);
    });
  }

  async function loadImageInto(img, url) {
    if (!img) return;
    try {
      let objUrl = imgCache.get(url);
      if (!objUrl) {
        const res = await api(url, { raw: true, timeout: 30000 });
        objUrl = URL.createObjectURL(await res.blob());
        imgCache.set(url, objUrl);
      }
      img.src = objUrl;
    } catch (e) {
      img.alt = "图片加载失败";
    }
  }

  function openImage(url) {
    const root = $("#imageRoot");
    root.innerHTML = '<div class="image-full" data-close="1"><img alt="题目原图" id="fullImg"></div>';
    root.querySelector("[data-close]").onclick = () => { root.innerHTML = ""; };
    loadImageInto($("#fullImg"), url);
  }

  function resetExamSession() {
    stopTimer();
    state.exam = {
      setup: state.exam.setup || { n: 10, mode: "weak", limit: 600 },
      session: null, questions: [], idx: 0, answers: {}, startedAt: 0,
      limit: 0, expiresAt: 0, timer: null, result: null, submitted: false, autoSubmitted: false,
    };
    try { sessionStorage.removeItem("exam_state"); } catch (e) { /* 忽略 */ }
  }

  function setToken(t) {
    state.token = t || "";
    if (t) localStorage.setItem(TOKEN_KEY, t);
    else {
      localStorage.removeItem(TOKEN_KEY);
      resetExamSession();
    }
    document.body.classList.toggle("authed", !!t);
    if (!t) {
      state.me = null;
      state.stats = null;
      document.body.classList.remove("is-admin");
    }
  }

  function applyTheme() {
    const t = state.theme;
    const html = document.documentElement;
    if (t === "auto") html.removeAttribute("data-theme");
    else html.setAttribute("data-theme", t);
    const meta = document.querySelector('meta[name="theme-color"]:not([media])');
    if (meta) meta.setAttribute("content", t === "dark" ? "#0e1320" : "#f4f6fb");
  }

  async function downloadFile(path) {
    try {
      const res = await api(path, { raw: true, timeout: 60000 });
      const blob = await res.blob();
      const cd = res.headers.get("content-disposition") || "";
      const m = cd.match(/filename="?([^";]+)"?/);
      const name = m ? m[1] : "examnotes-export";
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = name;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 8000);
      toast("已开始下载", "ok");
    } catch (e) {
      toast(e.message, "err");
    }
  }

  // ---------------------------------------------------------------- 事件委托
  const ACTIONS = {};
  const CHANGES = {};
  function on(act, fn) { ACTIONS[act] = fn; }
  function onChange(sel, fn) { CHANGES[sel] = fn; }

  document.addEventListener("click", (e) => {
    // 文件选择框自身的 click 会冒泡到这里，必须忽略，否则触发递归
    if (e.target && e.target.closest && e.target.closest('input[type="file"]')) return;
    const el = e.target && e.target.closest ? e.target.closest("[data-act]") : null;
    if (!el) return;
    const fn = ACTIONS[el.dataset.act];
    if (!fn) return;
    e.preventDefault();
    Promise.resolve(fn(el, e)).catch((err) => toast(err.message || String(err), "err"));
  });
  document.addEventListener("change", (e) => {
    const el = e.target.closest("[data-change]");
    if (!el) return;
    const fn = CHANGES[el.dataset.change];
    if (fn) Promise.resolve(fn(el, e)).catch((err) => toast(err.message || String(err), "err"));
  });

  // ---------------------------------------------------------------- 登录 / 注册
  let authMode = "login";

  function renderAuth() {
    closeSheet();
    document.body.classList.remove("authed", "is-admin");
    $("#pageTitle") && ($("#pageTitle").textContent = "登录");
    const siteName = (state.config && state.config.site_name) || "备考 AI 笔记";
    $("#siteName").textContent = siteName;
    const announcement = state.config && state.config.announcement;
    view.innerHTML =
      '<div class="auth">' +
      '<div class="auth-logo">备</div>' +
      "<h1>" + esc(siteName) + "</h1>" +
      '<div class="sub">AI 录入错题 · 间隔复习 · 知识点图谱 · 智能模考</div>' +
      (announcement ? '<div class="banner info"><span class="b-icon">📢</span><div>' + esc(announcement) + "</div></div>" : "") +
      '<div class="card auth-card">' +
      '<div class="segmented mb12">' +
      '<button data-act="auth-mode" data-v="login" class="' + (authMode === "login" ? "active" : "") + '">登录</button>' +
      '<button data-act="auth-mode" data-v="register" class="' + (authMode === "register" ? "active" : "") + '">注册</button>' +
      "</div>" +
      '<div class="field"><label class="label">用户名</label>' +
      '<input type="text" id="username" autocomplete="username" placeholder="3-32 位，中英文/数字/下划线"></div>' +
      '<div class="field"><label class="label">密码</label><div class="input-wrap">' +
      '<input type="password" id="password" autocomplete="' + (authMode === "login" ? "current-password" : "new-password") + '" placeholder="至少 8 位，含字母和数字">' +
      '<button class="suffix" type="button" data-act="toggle-pwd" data-target="password">显示</button></div></div>' +
      (authMode === "register"
        ? '<div class="field"><label class="label">邀请码（如需要）</label>' +
          '<input type="text" id="invite" placeholder="没有可留空" autocomplete="off"></div>'
        : "") +
      '<button class="btn block" data-act="auth-submit" id="authBtn" style="margin-top:6px">' +
      (authMode === "login" ? "登录" : "注册并登录") + "</button>" +
      '<div class="auth-hint">' +
      (authMode === "login"
        ? "忘记密码？请联系管理员重置（管理员可在运营后台操作）。"
        : "注册即表示同意 <a href=\"/terms\" target=\"_blank\">用户协议</a> 与 <a href=\"/privacy\" target=\"_blank\">隐私政策</a>。") +
      "</div></div></div>";

    $("#password").onkeydown = (e) => { if (e.key === "Enter") ACTIONS["auth-submit"](); };
  }

  on("auth-mode", (el) => { authMode = el.dataset.v; renderAuth(); });
  on("toggle-pwd", (el) => {
    const input = $("#" + el.dataset.target);
    if (!input) return;
    input.type = input.type === "password" ? "text" : "password";
    el.textContent = input.type === "password" ? "显示" : "隐藏";
  });
  on("auth-submit", async () => {
    const btn = $("#authBtn");
    const username = ($("#username").value || "").trim();
    const password = $("#password").value || "";
    if (!username || !password) return toast("请输入用户名和密码", "err");
    const body = { username, password };
    if (authMode === "register") body.invite_code = ($("#invite") ? $("#invite").value : "") || "";
    btn.classList.add("loading");
    try {
      const r = await apiPost("/api/auth/" + (authMode === "login" ? "login" : "register"), body);
      resetExamSession();
      setToken(r.token);
      await bootUser();
      toast("欢迎回来，" + (state.me.nickname || state.me.username), "ok");
      go("ingest");
    } catch (e) {
      toast(e.message, "err");
      btn.classList.remove("loading");
    }
  });

  async function logout() {
    try { await apiPost("/api/auth/logout"); } catch (e) { /* 令牌可能已失效 */ }
    setToken("");
    state.exam.session = null;
    renderAuth();
  }

  // ---------------------------------------------------------------- 启动 / 路由
  const TABS = ["ingest", "bank", "review", "exam", "diagnose", "graph", "admin"];
  const TITLES = {
    ingest: "录入", bank: "题库", review: "复习", exam: "模考",
    diagnose: "诊断", graph: "图谱", admin: "运营后台",
  };

  async function bootUser() {
    if (!state.token) return;
    state.me = await api("/api/auth/me");
    state.stats = await api("/api/stats");
    document.body.classList.add("authed");
    document.body.classList.toggle("is-admin", !!state.me.is_admin);
    const adminBtn = $("#adminBtn");
    adminBtn.classList.toggle("hidden", !state.me.is_admin);
    updateStatChip();
  }

  function updateStatChip() {
    const s = state.stats;
    const chip = $("#statChip");
    if (!s) { chip.textContent = ""; return; }
    chip.textContent = `题 ${s.questions} · 待复习 ${s.due}`;
    chip.title = s.quota_left != null ? `今日剩余额度 ${quotaText(s.quota_left)}` : "";
  }

  async function refreshStats() {
    if (!state.token) return;
    try {
      state.stats = await api("/api/stats");
      updateStatChip();
    } catch (e) { /* 静默 */ }
  }

  function go(tab) {
    if (!state.token) return renderAuth();
    if (tab === "admin" && !(state.me && state.me.is_admin)) tab = "ingest";
    if (location.hash !== "#/" + tab) location.hash = "#/" + tab;
    else renderTab(tab);
  }

  function renderTab(tab) {
    state.tab = tab;
    $$(".tabbar button").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    document.title = (TITLES[tab] || "") + " · " + ((state.config && state.config.site_name) || "备考 AI 笔记");
    view.innerHTML = '<div class="card"><div class="skeleton skeleton-line" style="width:40%"></div>' +
      '<div class="skeleton skeleton-line"></div><div class="skeleton skeleton-line" style="width:80%"></div></div>';
    const fn = VIEWS[tab] || VIEWS.ingest;
    Promise.resolve().then(fn).catch(showViewError);
  }

  function showViewError(err) {
    view.innerHTML = '<div class="card empty"><span class="e-icon">😵</span>' +
      '<div class="e-title">加载失败</div><div class="muted">' + esc(err.message || String(err)) + "</div>" +
      '<button class="btn ghost mt12" data-act="reload-view">重试</button></div>';
  }
  on("reload-view", () => renderTab(state.tab));

  window.addEventListener("hashchange", () => {
    if (!state.token) return renderAuth();
    const tab = location.hash.replace(/^#\/?/, "") || "ingest";
    if (TABS.indexOf(tab) < 0) return go("ingest");
    if (tab === "admin" && !(state.me && state.me.is_admin)) return go("ingest");
    renderTab(tab);
  });

  $$(".tabbar button").forEach((b) => {
    b.onclick = () => go(b.dataset.tab);
  });
  $("#settingsBtn").onclick = () => openSettings();
  $("#adminBtn").onclick = () => go("admin");

  // ---------------------------------------------------------------- 录入页
  async function renderIngest() {
    const [drafts, stats] = await Promise.all([
      api("/api/questions?status=draft&limit=20"),
      api("/api/stats"),
    ]);
    state.stats = stats;
    updateStatChip();
    const aiOn = ((state.config && state.config.ai_available) || stats.ai_available) &&
      !(state.config && state.config.ai_enabled === false);
    const maxMb = (state.config && state.config.max_upload_mb) || 8;

    view.innerHTML =
      (aiOn ? "" : '<div class="banner warn"><span class="b-icon">⚠️</span><div>' +
        "<b>尚未启用 AI 识别</b>：现在上传的图片 / 文字会先存为<b>人工草稿</b>，可在题库中手动补全。" +
        "配置环境变量 <span class=\"code\">EXAM_API_KEY</span> 后即可自动识别。</div></div>") +
      (stats.announcement ? '<div class="banner info"><span class="b-icon">📢</span><div>' + esc(stats.announcement) + "</div></div>" : "") +
      '<div class="card">' +
      '<div class="card-head"><h3 class="card-title">拍照 / 上传题目</h3>' +
      '<span class="badge">' + (quotaText(stats.quota_left, stats.quota_limit) === "不限"
        ? "今日额度不限"
        : "今日余 " + quotaText(stats.quota_left, stats.quota_limit) + " 题") + "</span></div>" +
      // 用原生 <label for="file"> 触发文件选择：不依赖 JS click，
      // 也不会出现 input.click() 事件冒泡导致的递归，桌面/微信内最稳。
      '<label class="upload" id="drop" for="file" aria-label="选择或拍摄题目图片">' +
      '<div style="font-size:32px">📷</div>' +
      "<div><b>点击拍照 / 选择图片</b></div>" +
      '<div class="muted small">支持 JPG / PNG / WEBP，可一次选多张（≤ ' +
      ((state.config && state.config.max_batch_files) || 6) + " 张，" + maxMb + "MB/张）</div>" +
      "</label>" +
      '<input type="file" id="file" accept="image/*" multiple hidden>' +
      '<div id="upStatus" class="list mt8"></div>' +
      "</div>" +
      '<div class="card">' +
      '<div class="card-head"><h3 class="card-title">粘贴文字错题</h3>' +
      '<span class="muted tiny" id="txtCount">0 字</span></div>' +
      '<textarea id="txt" rows="5" maxlength="' + ((state.config && state.config.max_text_chars) || 12000) + '" placeholder="粘贴题干、选项、答案或零散知识点……"></textarea>' +
      '<button class="btn block mt12" data-act="submit-text">AI 整理并入库</button>' +
      "</div>" +
      '<div class="card"><div class="card-head"><h3 class="card-title">手动建题</h3>' +
      '<button class="btn soft sm" data-act="manual-open">＋ 新建</button></div>' +
      '<div class="muted small">不依赖 AI，适合录入答案明确的选择题 / 填空题。</div></div>' +
      '<div class="card">' +
      '<div class="card-head"><h3 class="card-title">待确认草稿</h3>' +
      (drafts.total ? '<button class="btn ghost sm" data-act="confirm-all">全部确认</button>' : "") +
      "</div>" +
      '<div id="drafts">' + renderDraftList(drafts.items) + "</div>" +
      "</div>";

    $("#file").onchange = async (e) => {
      const files = Array.from(e.target.files || []);
      e.target.value = "";
      await uploadFiles(files);
    };
    const txt = $("#txt");
    txt.oninput = () => { $("#txtCount").textContent = txt.value.length + " 字"; };
    const drop = $("#drop");
    ["dragenter", "dragover"].forEach((ev) =>
      drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("drag"); }));
    ["dragleave", "drop"].forEach((ev) =>
      drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("drag"); }));
    drop.addEventListener("drop", (e) => uploadFiles(Array.from((e.dataTransfer && e.dataTransfer.files) || [])));
  }

  function renderDraftList(items) {
    if (!items || !items.length) {
      return '<div class="muted small">暂无草稿。上传图片或粘贴文字后，会先进入这里等你确认。</div>';
    }
    return '<div class="list">' + items.map((q) =>
      '<div class="list-item"><div class="li-main">' +
      '<div class="li-title">' + rich(q.stem) + "</div>" +
      '<div class="li-meta"><span class="badge warn">未确认</span><span>' + esc(q.subject || "未分类") + "</span>" +
      '<span>' + esc(relTime(q.created_at)) + "</span></div>" +
      '<div class="tags mt8">' + (q.knowledge_points || []).slice(0, 4).map((k) => '<span class="tag">' + esc(k) + "</span>").join("") + "</div>" +
      '<div class="li-actions">' +
      '<button class="btn soft sm" data-act="open-question" data-id="' + q.id + '">编辑 / 查看</button>' +
      '<button class="btn ok sm" data-act="confirm-question" data-id="' + q.id + '">确认</button>' +
      '<button class="btn ghost sm" data-act="delete-question" data-id="' + q.id + '">删除</button>' +
      "</div></div></div>").join("") + "</div>";
  }

  async function reloadDrafts() {
    try {
      const drafts = await api("/api/questions?status=draft&limit=20");
      const box = $("#drafts");
      if (box) box.innerHTML = renderDraftList(drafts.items);
      const head = $("#drafts") && $("#drafts").parentElement;
      if (head) {
        let btn = head.querySelector('[data-act="confirm-all"]');
        if (drafts.total && !btn) {
          btn = document.createElement("button");
          btn.className = "btn ghost sm";
          btn.dataset.act = "confirm-all";
          btn.textContent = "全部确认";
          head.querySelector(".card-head").appendChild(btn);
        } else if (!drafts.total && btn) btn.remove();
      }
    } catch (e) { /* 忽略 */ }
  }

  on("pick-file", () => {
    // 兼容旧 DOM / 键盘触发；新版界面由 <label for="file"> 原生打开选择器
    const f = $("#file");
    if (!f) return;
    f.value = "";
    f.click();
  });

  async function uploadFiles(files) {
    const maxBatch = (state.config && state.config.max_batch_files) || 6;
    const list = files.filter((f) => /^image\//.test(f.type) || /\.(jpe?g|png|webp|gif|bmp)$/i.test(f.name)).slice(0, maxBatch);
    if (!list.length) return toast("请选择图片文件", "err");
    if (files.length > maxBatch) toast(`一次最多 ${maxBatch} 张，已取前 ${maxBatch} 张`);
    const status = $("#upStatus");
    status.innerHTML = list.map((f, i) =>
      '<div class="list-item" data-up="' + i + '"><div class="li-main">' +
      '<div class="li-title">' + esc(f.name || "图片 " + (i + 1)) + "</div>" +
      '<div class="li-meta"><span class="badge">识别中…</span></div></div></div>').join("");

    const setStatus = (i, text, cls) => {
      const row = status.querySelector('[data-up="' + i + '"] .li-meta');
      if (row) row.innerHTML = '<span class="badge ' + (cls || "") + '">' + esc(text) + "</span>";
    };

    try {
      if (list.length === 1) {
        const fd = new FormData();
        fd.append("file", list[0]);
        const r = await api("/api/ingest/image", { method: "POST", form: fd, timeout: 180000 });
        setStatus(0, "✅ 已识别 " + r.count + " 道题", "ok");
        if (r.warning) toast(r.warning, "err");
        else toast("已识别 " + r.count + " 道题，去草稿确认", "ok");
      } else {
        const fd = new FormData();
        list.forEach((f) => fd.append("files", f));
        const r = await api("/api/ingest/batch", { method: "POST", form: fd, timeout: 300000 });
        r.results.forEach((x, i) => setStatus(i, "✅ " + x.count + " 道题", "ok"));
        (r.errors || []).forEach((e) => {
          const i = list.findIndex((f) => f.name === e.filename);
          if (i >= 0) setStatus(i, "❌ " + e.error, "bad");
        });
        toast("批量完成：共 " + r.total_questions + " 道题", "ok");
      }
      await refreshStats();
      await reloadDrafts();
    } catch (e) {
      toast(e.message, "err");
      $$("[data-up] .badge", status).forEach((b) => { if (b.textContent === "识别中…") { b.textContent = "失败"; b.className = "badge bad"; } });
    }
  }

  on("submit-text", async (el) => {
    const ta = $("#txt");
    const text = (ta.value || "").trim();
    if (!text) return toast("请先输入内容", "err");
    el.classList.add("loading");
    try {
      const r = await apiPost("/api/ingest/text", { text });
      toast(r.warning || ("已整理 " + r.count + " 道题"), r.warning ? "err" : "ok");
      ta.value = "";
      $("#txtCount").textContent = "0 字";
      await refreshStats();
      await reloadDrafts();
    } finally {
      el.classList.remove("loading");
    }
  });

  on("confirm-question", async (el) => {
    await apiPost("/api/questions/" + el.dataset.id + "/confirm");
    toast("已确认入库", "ok");
    await refreshStats();
    if (state.tab === "ingest") await reloadDrafts(); else renderTab("bank");
  });

  on("confirm-all", async () => {
    const list = await api("/api/questions?status=draft&limit=200");
    if (!list.items.length) return toast("没有待确认的草稿");
    await apiPost("/api/questions/bulk", { ids: list.items.map((q) => q.id), action: "confirm" });
    toast("已确认 " + list.items.length + " 道题", "ok");
    await refreshStats();
    await reloadDrafts();
  });

  on("delete-question", async (el) => {
    const ok = await dialog({ title: "删除题目", message: "删除后该题的复习卡片也会移除，且不可恢复。", danger: true, confirmText: "删除" });
    if (!ok) return;
    await api("/api/questions/" + el.dataset.id, { method: "DELETE" });
    toast("已删除", "ok");
    await refreshStats();
    if (state.tab === "ingest") await reloadDrafts();
    else if (state.tab === "bank") await loadBankList(true);
  });

  // 手动建题
  on("manual-open", () => openManualForm());
  function openManualForm() {
    openSheet("手动建题",
      '<div class="field"><label class="label">题干（必填，支持 LaTeX）</label>' +
      '<textarea id="m_stem" rows="4" placeholder="例如：已知 $f(x)=x^2$，求 $f\'(2)$"></textarea></div>' +
      '<div class="row"><div class="field grow"><label class="label">科目</label>' +
      '<input type="text" id="m_subject" value="数学"></div>' +
      '<div class="field" style="width:120px"><label class="label">题型</label>' +
      '<select id="m_qtype"><option value="choice">选择题</option><option value="fill">填空题</option>' +
      '<option value="essay" selected>解答题</option></select></div></div>' +
      '<div class="field"><label class="label">选项（每行一个，选择题填写）</label>' +
      '<textarea id="m_options" rows="3" placeholder="A. 1&#10;B. 2&#10;C. 3&#10;D. 4"></textarea></div>' +
      '<div class="field"><label class="label">答案</label><textarea id="m_answer" rows="2"></textarea></div>' +
      '<div class="field"><label class="label">解析（可选）</label><textarea id="m_analysis" rows="3"></textarea></div>' +
      '<div class="row"><div class="field grow"><label class="label">知识点（逗号分隔）</label>' +
      '<input type="text" id="m_kps" placeholder="导数，切线"></div>' +
      '<div class="field" style="width:100px"><label class="label">难度</label>' +
      '<select id="m_diff"><option>1</option><option>2</option><option selected>3</option><option>4</option><option>5</option></select></div></div>' +
      '<button class="btn block" data-act="manual-save">保存并生成复习卡</button>');

    ACTIONS["manual-save"] = async (btn) => {
      const stem = ($("#m_stem").value || "").trim();
      if (!stem) return toast("请填写题干", "err");
      const options = ($("#m_options").value || "").split(/\n/).map((s) => s.trim()).filter(Boolean);
      btn.classList.add("loading");
      try {
        await apiPost("/api/questions", {
          stem, subject: ($("#m_subject").value || "").trim() || "未分类",
          qtype: $("#m_qtype").value, options,
          answer: ($("#m_answer").value || "").trim(),
          analysis: ($("#m_analysis").value || "").trim(),
          difficulty: Number($("#m_diff").value) || 3,
          knowledge_points: ($("#m_kps").value || "").split(/[，,]/).map((s) => s.trim()).filter(Boolean),
          status: "confirmed",
        });
        closeSheet();
        toast("已保存", "ok");
        await refreshStats();
        if (state.tab === "ingest") await reloadDrafts();
      } finally { btn.classList.remove("loading"); }
    };
  }

  // ---------------------------------------------------------------- 题库页
  async function renderBank() {
    const cats = await api("/api/categories");
    const b = state.bank;
    const statusChips = [
      ["", "全部"], ["draft", "未确认"], ["confirmed", "已确认"], ["star", "⭐ 收藏"],
    ].map(([v, label]) =>
      '<button class="chip-btn ' + (b.status === v ? "active" : "") + '" data-act="bank-status" data-v="' + v + '">' + label + "</button>").join("");
    const subjectChips = '<button class="chip-btn ' + (!b.subject ? "active" : "") +
      '" data-act="bank-subject" data-v="">全部科目</button>' +
      cats.map((c) => '<button class="chip-btn ' + (b.subject === c.subject ? "active" : "") +
        '" data-act="bank-subject" data-v="' + esc(c.subject) + '">' + esc(c.subject) +
        ' <span class="n">' + c.count + "</span></button>").join("");
    const cur = cats.find((c) => c.subject === b.subject);
    const kpChips = cur && cur.kps.length
      ? '<div class="card"><div class="card-head"><h3 class="card-title">知识点</h3></div><div class="chips">' +
        '<button class="chip-btn ' + (b.kp == null ? "active" : "") + '" data-act="bank-kp" data-v="">全部</button>' +
        cur.kps.map((k) => '<button class="chip-btn ' + (b.kp === k.id ? "active" : "") +
          '" data-act="bank-kp" data-v="' + k.id + '">' + esc(k.name) +
          ' <span class="n">' + k.count + "</span></button>").join("") + "</div></div>"
      : "";

    view.innerHTML =
      '<div class="card">' +
      '<div class="input-wrap"><input type="text" id="bankSearch" placeholder="搜索题干 / 答案 / 解析…" value="' + esc(b.q) + '">' +
      (b.q ? '<button class="suffix" data-act="bank-clear">✕</button>' : "") + "</div>" +
      '<div class="chips mt12">' + statusChips + "</div></div>" +
      '<div class="card"><div class="chips">' + subjectChips + "</div></div>" +
      kpChips +
      '<div id="bankList"><div class="card"><div class="skeleton skeleton-line"></div>' +
      '<div class="skeleton skeleton-line" style="width:70%"></div></div></div>';

    const search = $("#bankSearch");
    search.oninput = debounce(() => {
      state.bank.q = search.value.trim();
      state.bank.offset = 0;
      loadBankList(true);
    }, 350);

    await loadBankList(true);
  }

  on("bank-status", (el) => {
    state.bank.status = el.dataset.v;
    state.bank.offset = 0;
    renderTab("bank");
  });
  on("bank-subject", (el) => {
    state.bank.subject = el.dataset.v;
    state.bank.kp = null;
    state.bank.offset = 0;
    renderTab("bank");
  });
  on("bank-kp", (el) => {
    state.bank.kp = el.dataset.v ? Number(el.dataset.v) : null;
    state.bank.offset = 0;
    renderTab("bank");
  });
  on("bank-clear", () => { state.bank.q = ""; renderTab("bank"); });

  function bankQuery(offset) {
    const b = state.bank;
    const params = new URLSearchParams();
    params.set("limit", "30");
    params.set("offset", String(offset || 0));
    if (b.status === "star") params.set("starred", "1");
    else if (b.status) params.set("status", b.status);
    if (b.kp) params.set("kp_id", String(b.kp));
    else if (b.subject) params.set("subject", b.subject);
    if (b.q) params.set("q", b.q);
    return "/api/questions?" + params.toString();
  }

  async function loadBankList(reset) {
    const box = $("#bankList");
    if (!box) return;
    if (state.bank.loading) return;
    state.bank.loading = true;
    try {
      if (reset) { state.bank.items = []; state.bank.offset = 0; }
      const data = await api(bankQuery(state.bank.offset));
      state.bank.items = state.bank.items.concat(data.items);
      state.bank.total = data.total;
      state.bank.offset = state.bank.items.length;
      renderBankList();
    } finally {
      state.bank.loading = false;
    }
  }

  function renderBankList() {
    const box = $("#bankList");
    if (!box) return;
    const items = state.bank.items;
    if (!items.length) {
      box.innerHTML = '<div class="card empty"><span class="e-icon">📭</span><div class="e-title">没有找到题目</div>' +
        '<div class="muted">换个筛选条件，或去「录入」添加新题。</div></div>';
      return;
    }
    box.innerHTML = '<div class="list">' + items.map((q) => {
      const status = q.status === "draft"
        ? '<span class="badge warn">未确认</span>'
        : '<span class="badge ok">已确认</span>';
      return '<div class="list-item"><div class="li-main">' +
        '<div class="li-title" data-act="open-question" data-id="' + q.id + '" style="cursor:pointer">' +
        rich(q.stem) + "</div>" +
        '<div class="li-meta">' + status + (q.starred ? '<span class="badge">⭐</span>' : "") +
        "<span>" + esc(q.subject || "未分类") + "</span>" +
        "<span>" + esc(relTime(q.created_at)) + "</span>" +
        "<span>难度 " + (q.difficulty || 3) + "</span></div>" +
        '<div class="tags mt8">' + (q.knowledge_points || []).slice(0, 4)
          .map((k) => '<span class="tag">' + esc(k) + "</span>").join("") + "</div>" +
        '<div class="li-actions">' +
        '<button class="btn ghost sm" data-act="open-question" data-id="' + q.id + '">详情</button>' +
        (q.status === "draft" ? '<button class="btn ok sm" data-act="confirm-question" data-id="' + q.id + '">确认</button>' : "") +
        '<button class="btn ghost sm" data-act="toggle-star" data-id="' + q.id + '" data-v="' + (q.starred ? 0 : 1) + '">' +
        (q.starred ? "取消收藏" : "收藏") + "</button>" +
        "</div></div></div>";
    }).join("") + "</div>" +
      (items.length < state.bank.total
        ? '<button class="btn ghost block mt12" data-act="bank-more">加载更多（' + items.length + "/" + state.bank.total + "）</button>"
        : '<div class="center muted tiny mt12">共 ' + state.bank.total + " 道题</div>");
  }

  on("bank-more", async () => { await loadBankList(false); });
  on("toggle-star", async (el) => {
    await api("/api/questions/" + el.dataset.id, { method: "PATCH", body: { starred: Number(el.dataset.v) } });
    toast(Number(el.dataset.v) ? "已收藏" : "已取消收藏", "ok");
    await loadBankList(true);
  });

  on("open-question", (el) => openQuestionSheet(Number(el.dataset.id)));

  async function openQuestionSheet(id) {
    const q = await api("/api/questions/" + id);
    const statusBadge = q.status === "draft" ? '<span class="badge warn">未确认</span>' : '<span class="badge ok">已确认</span>';
    const cards = (q.sr_cards || []).map((c) =>
      '<div class="answer-box"><div class="a-label">复习卡</div><div>' + rich(c.q) + "</div>" +
      '<div class="muted small mt8">' + rich(c.a) + "</div></div>").join("");
    openSheet("题目详情",
      '<div class="row wrap mb12">' + statusBadge + '<span class="tag gray">' + esc(q.subject || "未分类") + "</span>" +
      '<span class="tag gray">' + esc(qtypeName(q.qtype)) + "</span>" +
      '<span class="tag gray">难度 ' + (q.difficulty || 3) + "</span>" +
      (q.starred ? '<span class="tag">⭐ 已收藏</span>' : "") + "</div>" +
      (q.image_path ? '<img class="image-preview mb12" id="qImg" alt="题目原图" data-act="zoom-image" data-url="/api/questions/' + q.id + '/image">' : "") +
      '<div class="answer-box"><div class="a-label">题干</div><div class="q-stem">' + rich(q.stem) + "</div>" +
      ((q.options || []).length ? '<div class="options mt12">' + q.options.map((o, i) =>
        '<div class="option" style="cursor:default"><span class="opt-key">' + "ABCDEFGH"[i] + "</span><span>" + rich(o) + "</span></div>").join("") + "</div>" : "") +
      "</div>" +
      (q.answer ? '<div class="answer-box ok"><div class="a-label">答案</div><div>' + rich(q.answer) + "</div></div>" : "") +
      (q.analysis ? '<div class="answer-box"><div class="a-label">解析</div><div>' + rich(q.analysis) + "</div></div>" : "") +
      '<div class="tags mt12">' + (q.knowledge_points || []).map((k) => '<span class="tag">' + esc(k) + "</span>").join("") + "</div>" +
      (cards ? '<div class="divider"></div><div class="card-sub">间隔重复</div>' + cards : "") +
      '<div class="divider"></div>' +
      '<div class="row wrap">' +
      '<button class="btn ghost grow" data-act="edit-question" data-id="' + q.id + '">编辑</button>' +
      '<button class="btn soft grow" data-act="variants" data-id="' + q.id + '">🔁 举一反三</button>' +
      (q.status === "draft" ? '<button class="btn ok grow" data-act="confirm-question" data-id="' + q.id + '">确认</button>' : "") +
      "</div>" +
      '<div id="variantBox"></div>' +
      '<div class="muted tiny mt12">创建于 ' + esc(fmtDate(q.created_at)) + "</div>");

    if (q.image_path) loadImageInto($("#qImg"), "/api/questions/" + q.id + "/image");
  }

  function qtypeName(t) {
    return { choice: "选择题", fill: "填空题", essay: "解答题" }[t] || "题目";
  }

  on("zoom-image", (el) => openImage(el.dataset.url));

  on("edit-question", async (el) => {
    const q = await api("/api/questions/" + el.dataset.id);
    openSheet("编辑题目",
      '<div class="field"><label class="label">题干</label><textarea id="e_stem" rows="5">' + esc(q.stem) + "</textarea></div>" +
      '<div class="field"><label class="label">选项（每行一个，选择题）</label><textarea id="e_options" rows="3">' +
      esc((q.options || []).join("\n")) + "</textarea></div>" +
      '<div class="field"><label class="label">答案</label><textarea id="e_answer" rows="2">' + esc(q.answer || "") + "</textarea></div>" +
      '<div class="field"><label class="label">解析</label><textarea id="e_analysis" rows="3">' + esc(q.analysis || "") + "</textarea></div>" +
      '<div class="row"><div class="field grow"><label class="label">知识点（逗号分隔）</label>' +
      '<input type="text" id="e_kps" value="' + esc((q.knowledge_points || []).join("，")) + '"></div>' +
      '<div class="field" style="width:110px"><label class="label">难度</label><select id="e_diff">' +
      [1, 2, 3, 4, 5].map((i) => '<option ' + (q.difficulty === i ? "selected" : "") + ">" + i + "</option>").join("") +
      "</select></div></div>" +
      '<div class="row wrap"><button class="btn grow" data-act="save-question" data-id="' + q.id + '">保存</button>' +
      '<button class="btn ghost grow" data-act="open-question" data-id="' + q.id + '">取消</button></div>');

    ACTIONS["save-question"] = async (btn) => {
      btn.classList.add("loading");
      try {
        await api("/api/questions/" + btn.dataset.id, {
          method: "PATCH",
          body: {
            stem: $("#e_stem").value,
            answer: $("#e_answer").value,
            analysis: $("#e_analysis").value,
            difficulty: Number($("#e_diff").value) || 3,
            knowledge_points: ($("#e_kps").value || "").split(/[，,]/).map((s) => s.trim()).filter(Boolean),
          },
        });
        toast("已保存", "ok");
        await refreshStats();
        await openQuestionSheet(Number(btn.dataset.id));
        if (state.tab === "bank") await loadBankList(true);
      } finally { btn.classList.remove("loading"); }
    };
  });

  on("variants", async (el) => {
    const box = $("#variantBox");
    if (!box) return;
    box.innerHTML = '<div class="divider"></div><div class="muted small">检索题库 / 生成变式中…</div>';
    try {
      const r = await api("/api/questions/" + el.dataset.id + "/variants?n=3", { timeout: 180000 });
      box.innerHTML = '<div class="divider"></div><div class="card-head"><h3 class="card-title">🔁 举一反三</h3>' +
        '<span class="muted tiny">题库 ' + r.from_bank + " · AI " + r.ai_generated + (r.from_cache ? "（缓存）" : "") + "</span></div>" +
        (r.warning ? '<div class="banner warn"><span class="b-icon">⚠️</span><div>' + esc(r.warning) + "</div></div>" : "") +
        (r.variants.length ? '<div class="list">' + r.variants.map((v, i) =>
          '<div class="list-item"><div class="li-main">' +
          '<div class="li-meta">' + (v.source === "bank" ? "📚 题库相似题" : "🤖 AI 变式") + " · 难度 " + (v.difficulty || 3) + "</div>" +
          '<div class="q-stem mt8">' + rich(v.stem) + "</div>" +
          ((v.options || []).length ? '<div class="muted small mt8">' + v.options.map((o) => esc(o)).join("　") + "</div>" : "") +
          '<details class="mt8"><summary class="link small">查看答案与解析</summary>' +
          '<div class="answer-box mt8"><div class="a-label">答案</div><div>' + rich(v.answer || "—") + "</div>" +
          '<div class="a-label mt8">解析</div><div>' + rich(v.analysis || "—") + "</div></div></details>" +
          (v.source === "ai"
            ? '<div class="li-actions"><button class="btn ghost sm" data-act="save-variant" data-qid="' + el.dataset.id + '" data-i="' + i + '">存入题库</button></div>'
            : '<div class="li-actions"><button class="btn ghost sm" data-act="open-question" data-id="' + v.id + '">查看原题</button></div>') +
          "</div></div>").join("") + "</div>"
          : '<div class="muted small">暂无变式题</div>');
      ACTIONS["save-variant"] = async (btn) => {
        const v = r.variants[Number(btn.dataset.i)];
        let source = {};
        try { source = await api("/api/questions/" + btn.dataset.qid); } catch (e) { /* 可降级 */ }
        await apiPost("/api/questions/save-variant", {
          stem: v.stem, qtype: v.qtype || "essay", options: v.options || [],
          answer: v.answer || "", analysis: v.analysis || "",
          difficulty: v.difficulty || 3,
          knowledge_points: source.knowledge_points || [],
          subject: source.subject || "未分类",
        });
        toast("已存入题库（待确认）", "ok");
        await refreshStats();
      };
    } catch (e) {
      box.innerHTML = '<div class="divider"></div><div class="banner error"><span class="b-icon">⚠️</span><div>' + esc(e.message) + "</div></div>";
    }
  });

  // ---------------------------------------------------------------- 复习页
  async function renderReview() {
    const due = await api("/api/review/due?limit=50");
    state.review.queue = due;
    state.review.revealed = false;
    if (!due.length) return renderReviewEmpty();
    await showReviewCard();
  }

  async function renderReviewEmpty() {
    let stats = {}, forecast = { days: [], overdue: 0 };
    try { stats = await api("/api/review/stats"); } catch (e) { /* 忽略 */ }
    try { forecast = await api("/api/review/forecast?days=7"); } catch (e) { /* 忽略 */ }
    const days = forecast.days || [];
    const max = Math.max(1, ...days.map((d) => d.count));
    const bars = days.map((d) =>
      '<div class="bar-row"><div class="bar-label"><span>' + esc(d.date.slice(5)) + '</span><span class="muted">' +
      d.count + ' 张</span></div><div class="bar"><i style="width:' + Math.round(d.count / max * 100) + '%"></i></div></div>'
    ).join("") || '<div class="muted small">未来 7 天没有到期卡片</div>';
    view.innerHTML =
      '<div class="card center"><div style="font-size:40px">🎉</div>' +
      '<h3 class="card-title">今日复习已清空</h3>' +
      '<div class="muted small mt8">坚持间隔重复，记忆才会进入长期存储。</div>' +
      '<div class="stat-grid g3 mt12">' +
      '<div class="stat"><div class="num">' + (stats.today_reviews || 0) + '</div><div class="lbl">今日复习</div></div>' +
      '<div class="stat"><div class="num">' + (stats.streak_days || 0) + '</div><div class="lbl">连续打卡</div></div>' +
      '<div class="stat"><div class="num">' + (stats.accuracy_7d || 0) + '%</div><div class="lbl">7 日正确率</div></div>' +
      "</div>" +
      (state.review.lastCard
        ? '<button class="btn ghost sm mt12" data-act="review-undo" data-id="' + state.review.lastCard + '">↩︎ 撤销上一次评分</button>'
        : "") +
      "</div>" +
      '<div class="card"><div class="card-head"><h3 class="card-title">未来 7 天到期</h3></div>' + bars + "</div>" +
      '<div class="card"><div class="row wrap">' +
      '<button class="btn grow" data-act="go" data-v="ingest">去录入新题</button>' +
      '<button class="btn ghost grow" data-act="go" data-v="exam">做套模考</button></div></div>';
  }

  on("go", (el) => go(el.dataset.v));

  async function showReviewCard() {
    const q = state.review.queue[0];
    if (!q) return renderReviewEmpty();
    state.review.revealed = false;
    let preview = null;
    try { preview = await api("/api/review/" + q.id + "/preview"); } catch (e) { /* 可选 */ }
    const hints = preview ? preview.intervals : null;
    const left = state.review.queue.length;
    view.innerHTML =
      '<div class="card">' +
      '<div class="row between"><span class="muted small">' + esc(q.subject || "未分类") + " · 剩余 " + left + " 张</span>" +
      '<span class="muted tiny">' + (q.due ? "到期 " + fmtDate(q.due, false) : "") + "</span></div>" +
      '<div class="progress mt8"><i style="width:' + Math.round((1 - Math.min(1, left / 50)) * 100) + '%"></i></div>' +
      '<div class="q-stem" style="margin-top:14px">' + rich(q.front) + "</div>" +
      '<div id="answerArea"></div>' +
      '<button class="btn block mt12" data-act="reveal">显示答案（空格）</button>' +
      '<div id="gradeArea"></div>' +
      "</div>" +
      '<div class="row between">' +
      '<button class="btn ghost sm" data-act="review-undo" data-id="' + (state.review.lastCard || "") + '" id="undoBtn"' +
      (state.review.lastCard ? "" : " disabled") + ">↩︎ 撤销上次</button>" +
      '<span class="muted tiny">1 忘记 · 2 模糊 · 3 记得 · 4 简单</span></div>';

    ACTIONS["reveal"] = () => {
      state.review.revealed = true;
      $("#answerArea").innerHTML = '<div class="answer-box mt12"><div class="a-label">答案</div><div>' + rich(q.back) + "</div></div>";
      const gradeHtml = [[0, "忘记", hints ? hints[0] : ""], [3, "模糊", hints ? hints[3] : ""],
      [4, "记得", hints ? hints[4] : ""], [5, "简单", hints ? hints[5] : ""]]
        .map(([g, label, days]) =>
          '<button class="grade-btn" data-act="review-grade" data-g="' + g + '" data-id="' + q.id + '">' +
          "<b>" + label + "</b><small>" + (days ? fmtInterval(days) : "&nbsp;") + "</small></button>").join("");
      $("#gradeArea").innerHTML = '<div class="grade-row">' + gradeHtml + "</div>";
      $("[data-act='reveal']").classList.add("hidden");
      const undo = $("#undoBtn");
      if (undo) undo.disabled = false;
    };
    if (state.review.autoReveal) ACTIONS["reveal"]();
  }

  function fmtInterval(days) {
    days = Number(days) || 0;
    if (days < 1) return "<1 天";
    if (days < 30) return Math.round(days) + " 天";
    if (days < 365) return (days / 30).toFixed(1) + " 个月";
    return (days / 365).toFixed(1) + " 年";
  }

  on("review-grade", async (el) => {
    const grade = Number(el.dataset.g);
    const cardId = Number(el.dataset.id);
    el.classList.add("loading");
    try {
      const r = await apiPost("/api/review/" + cardId + "/grade", { grade });
      state.review.lastCard = cardId;
      state.review.queue.shift();
      toast("已记录 · 下次 " + fmtInterval(daysBetween(r.next_due)), "ok");
      await refreshStats();
      if (state.review.queue.length) await showReviewCard(); else await renderReviewEmpty();
    } finally { el.classList.remove("loading"); }
  });

  function daysBetween(due) {
    const d = parseDate(due);
    return d ? Math.max(0.5, (d.getTime() - Date.now()) / 86400000) : 1;
  }

  on("review-undo", async (el) => {
    try {
      await apiPost("/api/review/undo?card_id=" + el.dataset.id);
      state.review.lastCard = null;
      toast("已撤销", "ok");
      await renderReview();
    } catch (e) { toast(e.message, "err"); }
  });

  // ---------------------------------------------------------------- 模考页
  async function renderExam() {
    if (state.exam.session && !state.exam.submitted) {
      startTimer();
      return renderExamActive();
    }
    stopTimer();
    if (state.exam.result) return renderExamResult(state.exam.result);
    const [active, history] = await Promise.all([
      api("/api/exam/active").catch(() => ({ session: null })),
      api("/api/exam/history").catch(() => []),
    ]);
    if (active && active.session) {
      const s = active.session;
      view.innerHTML = '<div class="card"><div class="card-head"><h3 class="card-title">继续上次模考</h3>' +
        '<span class="badge warn">进行中</span></div>' +
        '<div class="muted small">共 ' + s.total + " 题，开始于 " + esc(fmtDate(s.created_at)) + "</div>" +
        '<div class="row wrap mt12"><button class="btn grow" data-act="exam-resume" data-id="' + s.id + '">继续答题</button>' +
        '<button class="btn ghost grow" data-act="exam-abandon" data-id="' + s.id + '">放弃</button></div></div>' +
        examSetupHtml(history);
      return;
    }
    view.innerHTML = examSetupHtml(history);
  }

  function examSetupHtml(history) {
    const s = state.exam.setup;
    const nChips = [5, 10, 20].map((n) =>
      '<button class="chip-btn ' + (s.n === n ? "active" : "") + '" data-act="exam-n" data-v="' + n + '">' + n + " 题</button>").join("");
    const modes = [["weak", "薄弱点优先"], ["all", "全库随机"], ["wrong", "历史错题"], ["starred", "收藏题"]]
      .map(([v, label]) => '<button class="chip-btn ' + (s.mode === v ? "active" : "") +
        '" data-act="exam-mode" data-v="' + v + '">' + label + "</button>").join("");
    const limits = [[0, "不限时"], [300, "5 分钟"], [600, "10 分钟"], [1200, "20 分钟"], [1800, "30 分钟"]]
      .map(([v, label]) => '<button class="chip-btn ' + (s.limit === v ? "active" : "") +
        '" data-act="exam-limit" data-v="' + v + '">' + label + "</button>").join("");
    const hist = (history || []).length
      ? '<div class="card"><div class="card-head"><h3 class="card-title">历史成绩</h3></div><div class="list">' +
        history.map((h) => '<div class="list-item"><div class="li-main"><div class="row between">' +
          '<b style="font-size:16px;color:' + (h.score >= 60 ? "var(--ok)" : "var(--bad)") + '">' + h.score + " 分</b>" +
          '<span class="muted tiny">' + esc(fmtDate(h.created_at)) + "</span></div>" +
          '<div class="li-meta">答对 ' + h.correct + "/" + h.total + " · " +
          esc({ weak: "薄弱点", all: "随机", wrong: "错题", starred: "收藏" }[h.mode] || h.mode) +
          (h.duration_sec ? " · 用时 " + fmtClock(h.duration_sec) : "") + "</div></div></div>").join("") + "</div></div>"
      : "";
    return '<div class="card"><div class="card-head"><h3 class="card-title">智能模拟考</h3></div>' +
      '<div class="muted small mb12">系统按你的薄弱知识点优先组卷，交卷后逐题讲评。</div>' +
      '<div class="label">题量</div><div class="chips mb12">' + nChips + "</div>" +
      '<div class="label">范围</div><div class="chips mb12">' + modes + "</div>" +
      '<div class="label">限时</div><div class="chips mb12">' + limits + "</div>" +
      '<button class="btn block" data-act="exam-start">开始模考</button></div>' + hist;
  }

  on("exam-n", (el) => { state.exam.setup.n = Number(el.dataset.v); renderTab("exam"); });
  on("exam-mode", (el) => { state.exam.setup.mode = el.dataset.v; renderTab("exam"); });
  on("exam-limit", (el) => { state.exam.setup.limit = Number(el.dataset.v); renderTab("exam"); });

  on("exam-start", async (el) => {
    el.classList.add("loading");
    try {
      const setup = state.exam.setup;
      const r = await apiPost("/api/exam/generate", {
        n: setup.n, mode: setup.mode,
        time_limit_sec: setup.limit > 0 ? setup.limit : 0,
      });
      if (!r.questions.length) {
        toast("题库为空，先去录入题目", "err");
        return;
      }
      initExam(r.session_id, r.questions, r.time_limit_sec, r.expires_at);
      renderTab("exam");
    } finally { el.classList.remove("loading"); }
  });

  function initExam(sessionId, questions, limit, expiresAt) {
    const now = Date.now();
    state.exam = {
      setup: state.exam.setup,
      session: sessionId,
      questions: questions,
      idx: 0,
      answers: {},
      startedAt: now,
      limit: (limit || 0) * 1000,
      expiresAt: expiresAt ? (parseDate(expiresAt) || new Date(now)).getTime() : 0,
      timer: null,
      result: null,
      submitted: false,
      autoSubmitted: false,
    };
    persistExam();
    startTimer();
  }

  function persistExam() {
    try {
      const e = state.exam;
      if (!e.session || e.submitted) return sessionStorage.removeItem("exam_state");
      sessionStorage.setItem("exam_state", JSON.stringify({
        session: e.session, questions: e.questions, answers: e.answers,
        expiresAt: e.expiresAt, limit: e.limit, startedAt: e.startedAt, idx: e.idx,
      }));
    } catch (err) { /* 存储可能被禁用 */ }
  }

  function remainingSec() {
    const e = state.exam;
    if (!e.limit) return Infinity;
    const end = e.expiresAt || (Date.now() + e.limit);
    return Math.max(0, Math.floor((end - Date.now()) / 1000));
  }

  function startTimer() {
    stopTimer();
    if (!state.exam.limit) return;
    state.exam.timer = setInterval(() => {
      const el = $("#examTimer");
      const left = remainingSec();
      if (el) {
        el.textContent = "⏱ " + fmtClock(left);
        el.classList.toggle("warn", left <= 60);
      }
      if (left <= 0) {
        stopTimer();
        toast("时间到，自动交卷", "err");
        submitExam(true);
      }
    }, 1000);
  }
  function stopTimer() {
    if (state.exam.timer) { clearInterval(state.exam.timer); state.exam.timer = null; }
  }

  async function renderExamActive() {
    const e = state.exam;
    const q = e.questions[e.idx];
    if (!q) return submitExam(false);
    const answered = Object.keys(e.answers).length;
    const opts = q.options || [];
    const optHtml = opts.length
      ? '<div class="options">' + opts.map((o, i) => {
        const key = "ABCDEFGH"[i];
        const sel = String(e.answers[q.id] || "") === String(o) || String(e.answers[q.id] || "") === key;
        return '<button class="option ' + (sel ? "sel" : "") + '" data-act="exam-choose" data-id="' + q.id +
          '" data-v="' + esc(o) + '"><span class="opt-key">' + key + "</span><span>" + rich(o) + "</span></button>";
      }).join("") + "</div>"
      : '<textarea id="examFill" rows="4" placeholder="输入你的答案（支持 LaTeX）">' + esc(e.answers[q.id] || "") + "</textarea>";

    view.innerHTML =
      '<div class="card tight">' +
      '<div class="row between"><div class="muted small">第 ' + (e.idx + 1) + "/" + e.questions.length + " 题 · 已答 " +
      answered + "</div>" +
      '<span class="timer" id="examTimer">' + (e.limit ? "⏱ " + fmtClock(remainingSec()) : "不限时") + "</span></div>" +
      '<div class="progress mt8"><i style="width:' + Math.round(answered / e.questions.length * 100) + '%"></i></div>' +
      "</div>" +
      '<div class="card">' +
      '<div class="li-meta mb8"><span class="tag gray">' + esc(qtypeName(q.qtype)) + "</span>" +
      '<span class="tag gray">难度 ' + (q.difficulty || 3) + "</span>" +
      (q.knowledge_points || []).slice(0, 3).map((k) => '<span class="tag">' + esc(k) + "</span>").join("") + "</div>" +
      (q.image_path ? '<img class="image-preview mb12" id="examImg" alt="题目原图">' : "") +
      '<div class="q-stem">' + rich(q.stem) + "</div>" +
      '<div class="mt12">' + optHtml + "</div>" +
      "</div>" +
      '<div class="row wrap">' +
      '<button class="btn ghost grow" data-act="exam-prev"' + (e.idx === 0 ? " disabled" : "") + ">上一题</button>" +
      '<button class="btn ghost grow" data-act="exam-sheet">答题卡</button>' +
      (e.idx === e.questions.length - 1
        ? '<button class="btn ok grow" data-act="exam-submit">交卷</button>'
        : '<button class="btn grow" data-act="exam-next">下一题</button>') +
      "</div>";

    if (q.image_path) loadImageInto($("#examImg"), "/api/questions/" + q.id + "/image");
    const fill = $("#examFill");
    if (fill) {
      fill.oninput = () => { e.answers[q.id] = fill.value; persistExam(); };
    }
  }

  on("exam-choose", (el) => {
    const id = Number(el.dataset.id);
    state.exam.answers[id] = el.dataset.v;
    persistExam();
    $$(".option", el.parentElement).forEach((b) => b.classList.remove("sel"));
    el.classList.add("sel");
  });
  on("exam-prev", () => { if (state.exam.idx > 0) { state.exam.idx--; renderExamActive(); } });
  on("exam-next", () => {
    saveFill();
    if (state.exam.idx < state.exam.questions.length - 1) { state.exam.idx++; renderExamActive(); }
  });
  on("exam-sheet", () => {
    const e = state.exam;
    openSheet("答题卡",
      '<div class="exam-nav">' + e.questions.map((q, i) => {
        const done = e.answers[q.id] !== undefined && String(e.answers[q.id]).trim() !== "";
        return '<button class="' + (done ? "done " : "") + (i === e.idx ? "cur" : "") +
          '" data-act="exam-jump" data-v="' + i + '">' + (i + 1) + "</button>";
      }).join("") + "</div>" +
      '<button class="btn ok block mt12" data-act="exam-submit">交卷</button>');
    ACTIONS["exam-jump"] = (btn) => {
      saveFill();
      state.exam.idx = Number(btn.dataset.v);
      closeSheet();
      renderExamActive();
    };
  });

  function saveFill() {
    const fill = $("#examFill");
    if (!fill) return;
    const q = state.exam.questions[state.exam.idx];
    if (!q) return;
    state.exam.answers[q.id] = fill.value;
    persistExam();
  }

  on("exam-submit", async () => {
    const e = state.exam;
    saveFill();
    const unanswered = e.questions.filter((q) => String(e.answers[q.id] || "").trim() === "").length;
    const ok = await dialog({
      title: "确认交卷",
      message: unanswered ? "还有 " + unanswered + " 道题未作答，确定交卷吗？" : "交卷后将立即批改，确定提交吗？",
      confirmText: "交卷",
    });
    if (!ok) return;
    await submitExam(false);
  });

  async function submitExam(auto) {
    const e = state.exam;
    if (!e.session || e.submitted) return;
    e.submitted = true;
    stopTimer();
    saveFill();
    try {
      const duration = e.limit ? Math.round((e.limit - remainingSec() * 1000) / 1000) : Math.round((Date.now() - e.startedAt) / 1000);
      const result = await apiPost("/api/exam/submit", {
        session_id: e.session,
        answers: e.answers,
        duration_sec: Math.max(0, duration),
        ai_grade: !!(state.config && state.config.ai_available),
      });
      e.result = result;
      e.session = null;
      sessionStorage.removeItem("exam_state");
      await refreshStats();
      if (state.tab === "exam") renderExamResult(result);
      else {
        toast("模考已交卷：得分 " + result.score, "ok");
        if (auto) go("exam");
      }
    } catch (err) {
      e.submitted = false;
      toast(err.message, "err");
      if (!auto) startTimer();
    }
  }

  function renderExamResult(r) {
    const graded = r.graded || 0;
    const pct = graded ? Math.round(r.correct / graded * 100) : 0;
    const pending = r.pending || [];
    const details = (r.details || []).filter((d) => !d.pending);
    view.innerHTML =
      '<div class="card center">' +
      ring(r.score, r.score, "得分") +
      '<div class="muted small">答对 ' + r.correct + " / " + graded + " 题" +
      (pending.length ? "（另有 " + pending.length + " 道主观题待自评）" : "") + "</div>" +
      (r.duration_sec ? '<div class="muted tiny mt8">用时 ' + fmtClock(r.duration_sec) +
        (r.time_limit_sec ? " / 限时 " + fmtClock(r.time_limit_sec) : "") + "</div>" : "") +
      '<div class="row wrap mt12"><button class="btn grow" data-act="exam-again">再考一套</button>' +
      '<button class="btn ghost grow" data-act="go" data-v="diagnose">查看诊断</button></div></div>' +
      (pending.length ? '<div class="card"><div class="card-head"><h3 class="card-title">主观题自评</h3>' +
        '<span class="muted tiny">对照参考答案给自己判分</span></div><div id="pendingBox">' +
        pending.map((p) => {
          const d = (r.details || []).find((x) => x.id === p.question_id) || {};
          return '<div class="card flat" data-pending="' + p.question_id + '">' +
            '<div class="q-stem">' + rich(d.stem || p.stem) + "</div>" +
            '<div class="answer-box mt8"><div class="a-label">你的作答</div><div>' + rich(d.your_answer || "未作答") + "</div></div>" +
            '<div class="answer-box ok mt8"><div class="a-label">参考答案</div><div>' + rich(d.correct_answer || "—") + "</div></div>" +
            (d.analysis ? '<div class="answer-box mt8"><div class="a-label">解析</div><div>' + rich(d.analysis) + "</div></div>" : "") +
            '<div class="row wrap mt8"><button class="btn ok sm" data-act="self-grade" data-id="' + p.question_id + '" data-v="1">✅ 我答对了</button>' +
            '<button class="btn danger-ghost sm" data-act="self-grade" data-id="' + p.question_id + '" data-v="0">❌ 答错了</button></div></div>';
        }).join("") + "</div></div>" : "") +
      '<div class="card"><div class="card-head"><h3 class="card-title">逐题讲评</h3>' +
      '<span class="muted tiny">' + details.length + " 题</span></div>" +
      (details.map((d) =>
        '<div class="card flat"><div class="row between"><span class="badge ' + (d.is_correct ? "ok" : "bad") + '">' +
        (d.is_correct ? "✅ 正确" : "❌ 错误") + "</span>" +
        '<span class="muted tiny">' + (d.knowledge_points || []).slice(0, 3).map((k) => esc(k)).join(" / ") + "</span></div>" +
        '<div class="q-stem mt8">' + rich(d.stem) + "</div>" +
        ((d.options || []).length ? '<div class="options mt8">' + d.options.map((o, i) =>
          '<div class="option" style="cursor:default"><span class="opt-key">' + "ABCDEFGH"[i] + "</span><span>" + rich(o) + "</span></div>").join("") + "</div>" : "") +
        '<div class="answer-box mt8"><div class="a-label">你的答案</div><div>' + rich(d.your_answer || "未作答") + "</div></div>" +
        '<div class="answer-box ok mt8"><div class="a-label">正确答案</div><div>' + rich(d.correct_answer || "—") + "</div></div>" +
        (d.analysis ? '<div class="answer-box mt8"><div class="a-label">解析</div><div>' + rich(d.analysis) + "</div></div>" : "") +
        (d.ai_feedback ? '<div class="banner info mt8"><span class="b-icon">🤖</span><div>' +
          esc(d.ai_feedback.feedback || "") + "</div></div>" : "") +
        "</div>").join("") || '<div class="muted small">暂无题目</div>') + "</div>";
  }

  on("exam-again", () => {
    state.exam.session = null;
    state.exam.result = null;
    state.exam.submitted = false;
    renderTab("exam");
  });

  on("self-grade", async (el) => {
    const id = Number(el.dataset.id);
    const ok = el.dataset.v === "1";
    const e = state.exam;
    const sessionId = e.result && e.result.session_id;
    if (!sessionId) return;
    const grades = {};
    grades[id] = ok;
    const r = await apiPost("/api/exam/" + sessionId + "/self-grade", { grades });
    e.result = r;
    toast("已记录自评", "ok");
    renderExamResult(r);
  });

  on("exam-resume", async (el) => {
    const sid = Number(el.dataset.id);
    const data = await api("/api/exam/" + sid);
    if (data.submitted) {
      state.exam.result = data.result;
      state.exam.submitted = true;
      renderExamResult(data.result);
      return;
    }
    const s = data.session;
    initExam(s.id, data.questions, s.time_limit_sec, data.expires_at);
    state.exam.answers = data.answers || {};
    renderExamActive();
  });

  on("exam-abandon", async (el) => {
    const ok = await dialog({ title: "放弃本次模考", message: "已作答内容不会计入成绩，确定放弃？", danger: true, confirmText: "放弃" });
    if (!ok) return;
    const sid = Number(el.dataset.id);
    await apiPost("/api/exam/submit", { session_id: sid, answers: {} });
    toast("已结束", "ok");
    renderTab("exam");
  });

  // ---------------------------------------------------------------- 诊断页
  async function renderDiagnose() {
    const [d, stats, examHistory] = await Promise.all([
      api("/api/diagnosis"),
      api("/api/review/stats").catch(() => ({})),
      api("/api/exam/history?limit=5").catch(() => []),
    ]);
    const heat = buildHeatmap(stats.activity || []);
    const weak = (d.weak_points || []).slice(0, 12);
    view.innerHTML =
      '<div class="card center">' + ring(d.predicted_score, d.predicted_score, "预测得分") +
      '<div class="muted small">基于 ' + d.total_kp + " 个知识点加权掌握度 · 覆盖率 " +
      Math.round((d.coverage || 0) * 100) + "%</div></div>" +
      '<div class="stat-grid g3">' +
      '<div class="stat"><div class="num">' + (d.avg_mastery ? Math.round(d.avg_mastery * 100) : 0) + '%</div><div class="lbl">平均掌握度</div></div>' +
      '<div class="stat"><div class="num">' + (d.reviewed_kp || 0) + "</div><div class=\"lbl\">已复习知识点</div></div>" +
      '<div class="stat"><div class="num">' + (d.untested_kp || 0) + '</div><div class="lbl">待测知识点</div></div>' +
      "</div>" +
      ((d.recommendations || []).length
        ? '<div class="card"><div class="card-head"><h3 class="card-title">今日建议</h3></div>' +
          d.recommendations.map((t) => '<div class="banner info"><span class="b-icon">💡</span><div>' + esc(t) + "</div></div>").join("") + "</div>"
        : "") +
      '<div class="card"><div class="card-head"><h3 class="card-title">科目掌握度</h3></div>' +
      (d.subjects.length ? d.subjects.map((s) =>
        '<div class="bar-row"><div class="bar-label"><span>' + esc(s.subject) + '（' + s.qcount + " 题）</span>" +
        '<span class="muted">' + Math.round(s.mastery * 100) + "%</span></div>" +
        '<div class="bar"><i class="' + (s.mastery >= 0.7 ? "ok" : s.mastery >= 0.5 ? "warn" : "bad") +
        '" style="width:' + Math.round(s.mastery * 100) + '%"></i></div></div>').join("")
        : '<div class="muted small">暂无科目数据</div>') + "</div>" +
      '<div class="card"><div class="card-head"><h3 class="card-title">薄弱知识点</h3>' +
      '<span class="muted tiny">点击直接针对练习</span></div>' +
      (weak.length ? '<div class="list">' + weak.map((p) =>
        '<div class="list-item"><div class="li-main">' +
        '<div class="row between"><b>' + esc(p.name) + '</b><span class="badge ' +
        (p.mastery < 0.4 ? "bad" : p.mastery < 0.6 ? "warn" : "ok") + '">' +
        Math.round(p.mastery * 100) + "%</span></div>" +
        '<div class="li-meta"><span>' + esc(p.subject) + "</span><span>题量 " + p.qcount + "</span>" +
        (p.reviews ? "<span>复习 " + p.reviews + " 次</span>" : "<span>尚未复习</span>") +
        (p.exam_acc != null ? "<span>模考正确率 " + Math.round(p.exam_acc * 100) + "%</span>" : "") + "</div>" +
        '<div class="li-actions"><button class="btn soft sm" data-act="practice-kp" data-id="' + p.id + '">练这个知识点</button></div>' +
        "</div></div>").join("") + "</div>"
        : '<div class="muted small">暂无薄弱点，继续保持 🎉</div>') + "</div>" +
      '<div class="card"><div class="card-head"><h3 class="card-title">学习热力图</h3>' +
      '<span class="muted tiny">近 90 天复习</span></div><div class="heatmap">' + heat + "</div></div>" +
      (examHistory.length ? '<div class="card"><div class="card-head"><h3 class="card-title">最近模考</h3></div>' +
        examHistory.map((h) => '<div class="row between" style="padding:5px 0;border-bottom:1px solid var(--line)">' +
          '<span class="muted small">' + esc(fmtDate(h.created_at, false)) + "</span>" +
          '<b style="color:' + (h.score >= 60 ? "var(--ok)" : "var(--bad)") + '">' + h.score + " 分</b></div>").join("") + "</div>" : "");
  }

  function buildHeatmap(activity) {
    const map = {};
    activity.forEach((a) => { map[a.date] = a.count; });
    const days = 91;
    const today = new Date();
    let html = "";
    const first = new Date(today);
    first.setDate(first.getDate() - (days - 1));
    for (let i = 0; i < first.getDay(); i++) html += '<span class="cell" style="opacity:0"></span>';
    for (let i = 0; i < days; i++) {
      const d = new Date(first);
      d.setDate(first.getDate() + i);
      const key = d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate());
      const c = map[key] || 0;
      const level = c === 0 ? 0 : c < 3 ? 1 : c < 8 ? 2 : c < 15 ? 3 : 4;
      html += '<span class="cell" data-level="' + level + '" title="' + key + "：" + c + ' 次"></span>';
    }
    return html;
  }

  on("practice-kp", async (el) => {
    const kpId = Number(el.dataset.id);
    try {
      const r = await apiPost("/api/exam/generate", { n: 10, mode: "all", kp_ids: [kpId], time_limit_sec: 600 });
      if (!r.questions.length) return toast("该知识点下暂无题目", "err");
      initExam(r.session_id, r.questions, r.time_limit_sec, r.expires_at);
      go("exam");
    } catch (e) { toast(e.message, "err"); }
  });

  // ---------------------------------------------------------------- 图谱页
  async function renderGraph() {
    const data = await api("/api/graph");
    if (!data.nodes.length) {
      view.innerHTML = '<div class="card empty"><span class="e-icon">🕸️</span><div class="e-title">还没有知识点关系</div>' +
        '<div class="muted">录入几道题并标注知识点后，这里会自动生成关系网络。</div>' +
        '<button class="btn mt12" data-act="go" data-v="ingest">去录入</button></div>';
      return;
    }
    view.innerHTML =
      '<div class="card"><div class="card-head"><h3 class="card-title">知识点关系网络</h3>' +
      '<span class="muted tiny">' + data.nodes.length + " 节点 · " + data.edges.length + " 连线</span></div>" +
      '<canvas id="graphCanvas" style="width:100%;height:440px;display:block"></canvas>' +
      '<div class="row wrap mt8 tiny muted">' +
      '<span><span class="status-dot" style="background:var(--ok)"></span> 掌握 ≥80%</span>' +
      '<span><span class="status-dot" style="background:var(--primary)"></span> 60-80%</span>' +
      '<span><span class="status-dot" style="background:var(--bad)"></span> &lt;60%</span>' +
      '<span>拖动平移 · 双指/滚轮缩放 · 点击节点查看</span></div></div>';
    drawGraph(data);
  }

  function drawGraph(data) {
    const canvas = $("#graphCanvas");
    if (!canvas) return;
    const dpr = window.devicePixelRatio || 1;
    const W = canvas.clientWidth, H = canvas.clientHeight || 440;
    canvas.width = W * dpr;
    canvas.height = H * dpr;
    const ctx = canvas.getContext("2d");
    // Canvas 不解析 CSS 变量，先把主题色取出来
    const css = getComputedStyle(document.documentElement);
    const palette = {
      ok: css.getPropertyValue("--ok").trim() || "#16a34a",
      primary: css.getPropertyValue("--primary").trim() || "#2563eb",
      bad: css.getPropertyValue("--bad").trim() || "#dc2626",
      muted: css.getPropertyValue("--muted").trim() || "#6b7280",
      text: css.getPropertyValue("--text").trim() || "#111827",
    };
    const nodes = data.nodes.map((n, i) => Object.assign(n, {
      x: W / 2 + Math.cos(i * 2.399) * (40 + (i % 5) * 26),
      y: H / 2 + Math.sin(i * 2.399) * (40 + (i % 7) * 20),
      vx: 0, vy: 0,
    }));
    const idMap = {};
    nodes.forEach((n) => { idMap[n.id] = n; });
    const edges = data.edges.filter((e) => idMap[e.source] && idMap[e.target]);
    const xf = { x: 0, y: 0, k: 1 };
    let dragging = null, panning = null, moved = 0, frames = 0;
    const RADIUS = (n) => 7 + Math.min(10, Math.sqrt(n.count || 0) * 3.2);

    function tick() {
      const alpha = Math.max(0.02, 1 - frames / 220);
      for (let i = 0; i < nodes.length; i++) {
        for (let j = i + 1; j < nodes.length; j++) {
          const a = nodes[i], b = nodes[j];
          let dx = a.x - b.x, dy = a.y - b.y;
          const d2 = Math.max(24, dx * dx + dy * dy);
          const f = (1800 * alpha) / d2;
          const d = Math.sqrt(d2);
          dx /= d; dy /= d;
          a.vx += f * dx; a.vy += f * dy;
          b.vx -= f * dx; b.vy -= f * dy;
        }
      }
      edges.forEach((e) => {
        const a = idMap[e.source], b = idMap[e.target];
        const dx = b.x - a.x, dy = b.y - a.y;
        const d = Math.max(1, Math.hypot(dx, dy));
        const f = ((d - 110) * 0.008) * alpha;
        a.vx += (dx / d) * f; a.vy += (dy / d) * f;
        b.vx -= (dx / d) * f; b.vy -= (dy / d) * f;
      });
      nodes.forEach((n) => {
        n.vx += (W / 2 - n.x) * 0.0008 * alpha;
        n.vy += (H / 2 - n.y) * 0.0008 * alpha;
        n.vx *= 0.86; n.vy *= 0.86;
        n.x += n.vx; n.y += n.vy;
      });
    }

    function draw() {
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, W, H);
      ctx.translate(xf.x, xf.y);
      ctx.scale(xf.k, xf.k);
      ctx.lineWidth = 1 / xf.k;
      ctx.strokeStyle = "rgba(140,150,170,.45)";
      edges.forEach((e) => {
        const a = idMap[e.source], b = idMap[e.target];
        ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
      });
      nodes.forEach((n) => {
        const r = RADIUS(n);
        ctx.beginPath();
        ctx.arc(n.x, n.y, r, 0, Math.PI * 2);
        ctx.fillStyle = skillColor(n.mastery, palette);
        ctx.globalAlpha = 0.9;
        ctx.fill();
        ctx.globalAlpha = 1;
        ctx.lineWidth = 1.4 / xf.k;
        ctx.strokeStyle = "rgba(255,255,255,.85)";
        ctx.stroke();
        if (r * xf.k > 7 || xf.k > 1.4) {
          ctx.fillStyle = palette.text;
          ctx.font = (11 / xf.k) + "px sans-serif";
          ctx.textAlign = "center";
          ctx.fillText(n.label, n.x, n.y + r + 13 / xf.k);
        }
      });
    }

    function loop() {
      if (!canvas.isConnected) return;
      tick(); draw();
      frames++;
      if (frames < 260) requestAnimationFrame(loop);
    }
    requestAnimationFrame(loop);

    function toGraph(ev) {
      const rect = canvas.getBoundingClientRect();
      return {
        x: (ev.clientX - rect.left - xf.x) / xf.k,
        y: (ev.clientY - rect.top - xf.y) / xf.k,
      };
    }
    canvas.addEventListener("pointerdown", (ev) => {
      const p = toGraph(ev);
      let hit = null;
      nodes.forEach((n) => {
        if (Math.hypot(n.x - p.x, n.y - p.y) < RADIUS(n) + 6 / xf.k) hit = n;
      });
      moved = 0;
      if (hit) dragging = hit;
      else panning = { x: ev.clientX - xf.x, y: ev.clientY - xf.y };
      canvas.setPointerCapture(ev.pointerId);
    });
    canvas.addEventListener("pointermove", (ev) => {
      moved += Math.abs(ev.movementX || 0) + Math.abs(ev.movementY || 0);
      if (dragging) {
        const p = toGraph(ev);
        dragging.x = p.x; dragging.y = p.y;
        dragging.vx = 0; dragging.vy = 0;
        draw();
      } else if (panning) {
        xf.x = ev.clientX - panning.x;
        xf.y = ev.clientY - panning.y;
        draw();
      }
    });
    canvas.addEventListener("pointerup", (ev) => {
      if (dragging && moved < 8) openKpSheet(dragging);
      dragging = null; panning = null;
    });
    canvas.addEventListener("wheel", (ev) => {
      ev.preventDefault();
      const rect = canvas.getBoundingClientRect();
      const mx = ev.clientX - rect.left, my = ev.clientY - rect.top;
      const factor = ev.deltaY < 0 ? 1.12 : 0.9;
      const k2 = Math.max(0.5, Math.min(2.6, xf.k * factor));
      xf.x = mx - (mx - xf.x) * (k2 / xf.k);
      xf.y = my - (my - xf.y) * (k2 / xf.k);
      xf.k = k2;
      draw();
    }, { passive: false });
  }

  function openKpSheet(node) {
    const m = node.mastery == null ? 0 : node.mastery;
    openSheet("知识点 · " + node.label,
      '<div class="row wrap mb12"><span class="tag gray">' + esc(node.group) + "</span>" +
      '<span class="tag">题量 ' + (node.count || 0) + "</span>" +
      '<span class="badge ' + (m >= 0.8 ? "ok" : m >= 0.6 ? "" : "bad") + '">掌握度 ' +
      Math.round(m * 100) + "%</span></div>" +
      barLabeled("掌握度", m * 100, m >= 0.8 ? "ok" : m >= 0.6 ? "" : "bad") +
      '<div class="row wrap mt12">' +
      '<button class="btn grow" data-act="practice-kp" data-id="' + node.kp_id + '">练这个知识点</button>' +
      '<button class="btn ghost grow" data-act="bank-for-kp" data-id="' + node.kp_id + '" data-subject="' + esc(node.group) + '">查看相关题</button>' +
      "</div>");
  }

  on("bank-for-kp", (el) => {
    state.bank.subject = el.dataset.subject;
    state.bank.kp = Number(el.dataset.id);
    closeSheet();
    go("bank");
  });

  // ---------------------------------------------------------------- 运营后台
  async function renderAdmin() {
    if (!state.me || !state.me.is_admin) {
      view.innerHTML = '<div class="card empty"><span class="e-icon">🔒</span><div class="e-title">需要管理员权限</div></div>';
      return;
    }
    const tabs = [["overview", "总览"], ["users", "用户"], ["settings", "设置"], ["audit", "日志"]];
    const sub = state.admin.tab;
    view.innerHTML = '<div class="segmented mb12">' + tabs.map(([v, label]) =>
      '<button data-act="admin-tab" data-v="' + v + '" class="' + (sub === v ? "active" : "") + '">' + label + "</button>").join("") +
      '</div><div id="adminBody"><div class="card"><div class="skeleton skeleton-line"></div></div></div>';
    const body = $("#adminBody");
    try {
      if (sub === "overview") body.innerHTML = await adminOverview();
      else if (sub === "users") body.innerHTML = await adminUsers();
      else if (sub === "settings") body.innerHTML = await adminSettings();
      else body.innerHTML = await adminAudit();
    } catch (e) {
      body.innerHTML = '<div class="banner error"><span class="b-icon">⚠️</span><div>' + esc(e.message) + "</div></div>";
    }
  }

  on("admin-tab", (el) => {
    state.admin.tab = el.dataset.v;
    localStorage.setItem(ADMIN_STORE, state.admin.tab);
    renderAdmin();
  });

  async function adminOverview() {
    const s = await api("/api/admin/stats");
    const maxQ = Math.max(1, ...s.daily.map((d) => d.questions));
    const daily = s.daily.map((d) =>
      '<div class="bar-row"><div class="bar-label"><span>' + esc(d.date.slice(5)) + "</span>" +
      '<span class="muted">' + d.questions + " 题 / +" + d.new_users + " 人</span></div>" +
      '<div class="bar"><i style="width:' + Math.round(d.questions / maxQ * 100) + '%"></i></div></div>').join("") ||
      '<div class="muted small">暂无数据</div>';
    const eng = s.today_engines || {};
    const usage = s.ai_usage || { days: [], total_cost: 0, total_calls: 0, total_tokens: 0 };
    const top = (s.top_users || []).map((u, i) =>
      '<div class="row between" style="padding:5px 0;border-bottom:1px solid var(--line)">' +
      "<span>" + (i + 1) + ". " + esc(u.username) + ' <span class="badge">' + esc(u.plan || "free") + "</span></span>" +
      '<span class="muted small">' + u.total + " 题 / 近7天 " + (u.last7d || 0) + "</span></div>").join("") ||
      '<div class="muted small">暂无数据</div>';
    return '<div class="stat-grid">' +
      '<div class="stat"><div class="num">' + s.users_total + '</div><div class="lbl">注册用户</div></div>' +
      '<div class="stat"><div class="num">' + s.active_7d + '</div><div class="lbl">7 日活跃</div></div>' +
      '<div class="stat"><div class="num">' + s.questions_total + '</div><div class="lbl">累计题目</div></div>' +
      '<div class="stat"><div class="num">' + (s.questions_today || 0) + '</div><div class="lbl">今日录入</div></div>' +
      "</div>" +
      '<div class="card"><div class="card-head"><h3 class="card-title">近 14 天用量</h3>' +
      '<span class="muted tiny">AI 成本约 ¥' + (usage.total_cost || 0) + "</span></div>" + daily + "</div>" +
      '<div class="card"><div class="card-head"><h3 class="card-title">今日识别引擎</h3></div>' +
      '<div class="row wrap">' +
      '<span class="tag">缓存 ' + (eng.cache || 0) + "</span>" +
      '<span class="tag">本地OCR ' + (eng.local_ocr || 0) + "</span>" +
      '<span class="tag">视觉 ' + (eng.vision || 0) + "</span>" +
      '<span class="tag">文本 ' + (eng.text || 0) + "</span>" +
      '<span class="tag gray">人工 ' + (eng.manual || 0) + "</span>" +
      '<span class="tag gray">变式 ' + (eng.variant || 0) + "</span></div>" +
      '<div class="muted tiny mt8">AI 可用：' + (s.ai_available ? "是" : "否（未配置密钥）") +
      " · 近 14 天调用 " + (usage.total_calls || 0) + " 次 / " + (usage.total_tokens || 0) + " tokens</div></div>" +
      '<div class="card"><div class="card-head"><h3 class="card-title">用户用量 Top10</h3></div>' + top + "</div>";
  }

  async function adminUsers() {
    const data = await api("/api/admin/users?limit=100");
    state.admin.users = data.items;
    const rows = data.items.map((u) =>
      '<tr data-uid="' + u.id + '">' +
      '<td class="wrap"><b>' + esc(u.username) + "</b>" + (u.nickname ? '<div class="muted tiny">' + esc(u.nickname) + "</div>" : "") + "</td>" +
      '<td><span class="badge ' + (u.is_active ? "ok" : "bad") + '">' + (u.is_active ? "正常" : "禁用") + "</span>" +
      (u.is_admin ? ' <span class="badge warn">管理员</span>' : "") + "</td>" +
      "<td>" + u.questions + "</td><td>" + (u.questions_today || 0) + "</td>" +
      '<td><select data-change="admin-plan" data-uid="' + u.id + '">' +
      ["free", "pro", "max"].map((p) => '<option ' + (u.plan === p ? "selected" : "") + ">" + p + "</option>").join("") + "</select></td>" +
      '<td><input type="number" min="0" max="100000" value="' + (u.daily_limit || 0) + '" style="width:78px" data-uid="' + u.id + '" id="limit_' + u.id + '"></td>' +
      '<td class="wrap"><div class="row" style="gap:4px">' +
      '<button class="btn ghost sm" data-act="admin-save-limit" data-id="' + u.id + '">限额</button>' +
      '<button class="btn ghost sm" data-act="admin-toggle" data-id="' + u.id + '" data-v="' + (u.is_active ? 0 : 1) + '">' + (u.is_active ? "禁用" : "启用") + "</button>" +
      '<button class="btn ghost sm" data-act="admin-reset" data-id="' + u.id + '">重置密码</button>' +
      '<button class="btn danger-ghost sm" data-act="admin-delete" data-id="' + u.id + '">删除</button>' +
      "</div></td></tr>").join("");
    return '<div class="card"><div class="card-head"><h3 class="card-title">用户管理</h3>' +
      '<span class="muted tiny">共 ' + data.total + " 人</span></div>" +
      '<div class="table-wrap"><table class="table"><thead><tr>' +
      "<th>用户</th><th>状态</th><th>总题量</th><th>今日</th><th>套餐</th><th>日限额</th><th>操作</th>" +
      "</tr></thead><tbody>" + (rows || '<tr><td colspan="7" class="muted">暂无用户</td></tr>') + "</tbody></table></div></div>";
  }

  CHANGES["admin-plan"] = async (el) => {
    await api("/api/admin/users/" + el.dataset.uid, { method: "PATCH", body: { plan: el.value } });
    toast("套餐已更新", "ok");
  };
  on("admin-save-limit", async (el) => {
    const id = el.dataset.id;
    const input = $("#limit_" + id);
    await api("/api/admin/users/" + id, { method: "PATCH", body: { daily_limit: Number(input.value) || 0 } });
    toast("日限额已更新", "ok");
  });
  on("admin-toggle", async (el) => {
    await api("/api/admin/users/" + el.dataset.id, { method: "PATCH", body: { is_active: Number(el.dataset.v) } });
    toast("状态已更新", "ok");
    renderAdmin();
  });
  on("admin-reset", async (el) => {
    const pwd = await dialog({ title: "重置密码", message: "请输入新密码（至少 8 位，含字母和数字）：", input: true, placeholder: "新密码" });
    if (!pwd) return;
    await apiPost("/api/admin/users/" + el.dataset.id + "/reset-password", { new_password: pwd });
    toast("密码已重置", "ok");
  });
  on("admin-delete", async (el) => {
    const ok = await dialog({ title: "删除用户", message: "将永久删除该用户及其全部题目、复习记录，不可恢复。", danger: true, confirmText: "删除" });
    if (!ok) return;
    await api("/api/admin/users/" + el.dataset.id, { method: "DELETE" });
    toast("已删除", "ok");
    renderAdmin();
  });

  async function adminSettings() {
    const data = await api("/api/admin/settings");
    const v = data.values;
    state.admin.settings = v;
    return '<div class="card"><div class="card-head"><h3 class="card-title">运营设置</h3></div>' +
      '<div class="field"><label class="label">站点名称</label><input type="text" id="st_site" value="' + esc(v.site_name) + '"></div>' +
      '<div class="field"><label class="label">站内公告（留空不显示）</label><textarea id="st_announce" rows="2">' + esc(v.announcement || "") + "</textarea></div>" +
      '<div class="field"><label class="label">客服联系方式</label><input type="text" id="st_support" value="' + esc(v.support_contact || "") + '"></div>' +
      '<div class="row between" style="padding:8px 0"><span>开放注册</span><label class="switch"><input type="checkbox" id="st_register" ' + (v.register_open ? "checked" : "") + '><span class="track"></span></label></div>' +
      '<div class="row between" style="padding:8px 0"><span>启用 AI 识别</span><label class="switch"><input type="checkbox" id="st_ai" ' + (v.ai_enabled ? "checked" : "") + '><span class="track"></span></label></div>' +
      '<div class="row between" style="padding:8px 0"><span>维护模式（仅管理员可用）</span><label class="switch"><input type="checkbox" id="st_maint" ' + (v.maintenance ? "checked" : "") + '><span class="track"></span></label></div>' +
      '<div class="field mt8"><label class="label">注册邀请码（留空不校验）</label><input type="text" id="st_invite" value="' + esc(v.invite_code || "") + '"></div>' +
      '<div class="row"><div class="field grow"><label class="label">默认每日限额</label><input type="number" id="st_limit" value="' + v.daily_limit_default + '"></div>' +
      '<div class="field grow"><label class="label">单图上限 MB</label><input type="number" id="st_upload" value="' + v.max_upload_mb + '"></div></div>' +
      '<div class="row"><div class="field grow"><label class="label">free 套餐限额</label><input type="number" id="st_plan_free" value="' + (v.plan_limits.free || 30) + '"></div>' +
      '<div class="field grow"><label class="label">pro</label><input type="number" id="st_plan_pro" value="' + (v.plan_limits.pro || 200) + '"></div>' +
      '<div class="field grow"><label class="label">max</label><input type="number" id="st_plan_max" value="' + (v.plan_limits.max || 1000) + '"></div></div>' +
      '<button class="btn block mt12" data-act="admin-save-settings">保存设置</button>' +
      '<div class="muted tiny mt8">提示：修改限额/邀请码会立即生效，无需重启服务。</div></div>';
  }

  on("admin-save-settings", async (el) => {
    el.classList.add("loading");
    try {
      const r = await api("/api/admin/settings", { method: "PUT", body: { values: {
        site_name: $("#st_site").value.trim(),
        announcement: $("#st_announce").value,
        support_contact: $("#st_support").value.trim(),
        register_open: $("#st_register").checked,
        ai_enabled: $("#st_ai").checked,
        maintenance: $("#st_maint").checked,
        invite_code: $("#st_invite").value.trim(),
        daily_limit_default: Number($("#st_limit").value) || 60,
        max_upload_mb: Number($("#st_upload").value) || 8,
        plan_limits: {
          free: Number($("#st_plan_free").value) || 30,
          pro: Number($("#st_plan_pro").value) || 200,
          max: Number($("#st_plan_max").value) || 1000,
        },
      } } });
      if (r.errors && r.errors.length) toast(r.errors.join("；"), "err");
      else toast("设置已保存", "ok");
      state.config = await api("/api/public/config");
      $("#siteName").textContent = state.config.site_name;
      await refreshStats();
    } finally { el.classList.remove("loading"); }
  });

  async function adminAudit() {
    const data = await api("/api/admin/audit?limit=100");
    return '<div class="card"><div class="card-head"><h3 class="card-title">操作日志</h3></div>' +
      (data.items.length ? '<div class="list">' + data.items.map((a) =>
        '<div class="list-item"><div class="li-main"><div class="row between">' +
        "<b>" + esc(a.action) + '</b><span class="muted tiny">' + esc(fmtDate(a.created_at)) + "</span></div>" +
        '<div class="li-meta"><span>' + esc(a.username || "系统") + "</span>" +
        (a.ip ? "<span>" + esc(a.ip) + "</span>" : "") + "</div>" +
        (a.detail ? '<div class="muted tiny mt8" style="word-break:break-all">' + esc(a.detail) + "</div>" : "") +
        "</div></div>").join("") + "</div>" : '<div class="muted small">暂无日志</div>') + "</div>";
  }

  // ---------------------------------------------------------------- 设置面板
  function openSettings() {
    const me = state.me || {};
    const s = state.stats || {};
    openSheet("设置",
      '<div class="card flat"><div class="row between"><div>' +
      '<div style="font-weight:700;font-size:16px">' + esc(me.nickname || me.username || "") + "</div>" +
      '<div class="muted tiny">加入于 ' + esc(fmtDate(me.created_at, false)) + "</div></div>" +
      '<span class="plan-pill">' + esc(me.plan || "free") + "</span></div>" +
      (s.quota_limit ? '<div class="mt12"><div class="bar-label"><span>今日 AI 录入额度</span>' +
        "<span>" + (s.quota_used || 0) + " / " + quotaText(s.quota_limit) + "</span></div>" +
        '<div class="progress"><i style="width:' + Math.round((s.quota_used || 0) / s.quota_limit * 100) + '%"></i></div></div>' : "") +
      "</div>" +
      '<div class="card flat"><div class="card-head"><h3 class="card-title">主题</h3></div>' +
      '<div class="segmented">' +
      [["auto", "跟随系统"], ["light", "浅色"], ["dark", "深色"]].map(([v, l]) =>
        '<button data-act="set-theme" data-v="' + v + '" class="' + (state.theme === v ? "active" : "") + '">' + l + "</button>").join("") +
      "</div></div>" +
      '<div class="card flat"><div class="card-head"><h3 class="card-title">修改密码</h3></div>' +
      '<div class="field"><input type="password" id="p_old" placeholder="当前密码" autocomplete="current-password"></div>' +
      '<div class="field"><input type="password" id="p_new" placeholder="新密码（至少 8 位，含字母和数字）" autocomplete="new-password"></div>' +
      '<button class="btn block" data-act="change-password">保存新密码</button></div>' +
      '<div class="card flat"><div class="card-head"><h3 class="card-title">数据导出</h3></div>' +
      '<div class="muted small mb12">数据永远属于你。可导出全量 JSON、可读 Markdown、Anki CSV 或题库明细。</div>' +
      '<div class="row wrap">' +
      '<button class="btn ghost sm" data-act="download" data-path="/api/me/export">JSON</button>' +
      '<button class="btn ghost sm" data-act="download" data-path="/api/me/export/markdown">Markdown</button>' +
      '<button class="btn ghost sm" data-act="download" data-path="/api/me/export/anki">Anki CSV</button>' +
      '<button class="btn ghost sm" data-act="download" data-path="/api/me/export/csv">题库 CSV</button>' +
      "</div></div>" +
      '<div class="card flat"><div class="card-head"><h3 class="card-title">关于</h3></div>' +
      '<div class="muted small">版本 ' + esc((state.config && state.config.version) || "3.0.0") +
      " · AI " + ((state.config && state.config.ai_available) ? "已启用" : "未配置") + "</div>" +
      '<div class="row wrap mt8"><a class="btn ghost sm" href="/terms" target="_blank">用户协议</a>' +
      '<a class="btn ghost sm" href="/privacy" target="_blank">隐私政策</a></div></div>' +
      '<button class="btn ghost block" data-act="logout">退出登录</button>' +
      '<button class="btn danger-ghost block mt8" data-act="delete-account">注销账号并删除全部数据</button>');
  }

  on("set-theme", (el) => {
    state.theme = el.dataset.v;
    localStorage.setItem(THEME_KEY, state.theme);
    applyTheme();
    openSettings();   // 只重开设置面板，避免打断当前复习/答题进度
  });
  on("change-password", async (el) => {
    const oldPwd = $("#p_old").value, newPwd = $("#p_new").value;
    if (!oldPwd || !newPwd) return toast("请填写完整", "err");
    const r = await apiPost("/api/auth/password", { old_password: oldPwd, new_password: newPwd });
    setToken(r.token);
    toast("密码已修改", "ok");
    closeSheet();
  });
  on("download", (el) => downloadFile(el.dataset.path));
  on("logout", async () => {
    closeSheet();
    await logout();
  });
  on("delete-account", async () => {
    const pwd = await dialog({
      title: "注销账号", danger: true, input: true,
      message: "这将永久删除你的账号、全部题目、复习记录和模考试卷，不可恢复。请输入密码确认：",
      confirmText: "永久删除",
    });
    if (!pwd) return;
    await api("/api/me", { method: "DELETE", body: { password: pwd } });
    closeSheet();
    setToken("");
    toast("账号已注销", "ok");
    renderAuth();
  });

  // ---------------------------------------------------------------- 各页面注册
  const VIEWS = {
    ingest: renderIngest,
    bank: renderBank,
    review: renderReview,
    exam: renderExam,
    diagnose: renderDiagnose,
    graph: renderGraph,
    admin: renderAdmin,
  };

  // ---------------------------------------------------------------- 键盘快捷键
  document.addEventListener("keydown", (e) => {
    if (!state.token || state.tab !== "review") return;
    if (e.target && /input|textarea|select/i.test(e.target.tagName)) return;
    if (e.key === " " && !state.review.revealed) {
      e.preventDefault();
      if (ACTIONS["reveal"]) ACTIONS["reveal"]();
    } else if (state.review.revealed && /^[1-4]$/.test(e.key)) {
      const map = { 1: 0, 2: 3, 3: 4, 4: 5 };
      const btn = document.querySelector('[data-act="review-grade"][data-g="' + map[e.key] + '"]');
      if (btn) btn.click();
    }
  });

  // ---------------------------------------------------------------- 在线状态
  window.addEventListener("online", () => { state.online = true; toast("网络已恢复", "ok"); });
  window.addEventListener("offline", () => { state.online = false; toast("网络已断开，部分操作不可用", "err"); });

  // ---------------------------------------------------------------- 启动
  async function boot() {
    applyTheme();
    try {
      state.config = await api("/api/public/config");
      if (state.config.site_name) $("#siteName").textContent = state.config.site_name;
    } catch (e) { /* 后端未启动时仍可显示登录页 */ }
    registerSW();
    if (state.token) {
      try {
        await bootUser();
      } catch (e) {
        if (e && e.status === 503) {
          renderMaintenance(e.message);
          return;
        }
        setToken("");
      }
    }
    if (!state.token) {
      renderAuth();
      return;
    }
    const tab = location.hash.replace(/^#\/?/, "") || "ingest";
    go(TABS.indexOf(tab) >= 0 ? tab : "ingest");
  }

  function renderMaintenance(message) {
    closeSheet();
    view.innerHTML = '<div class="card empty" style="margin-top:12vh">' +
      '<span class="e-icon">🛠️</span><div class="e-title">系统维护中</div>' +
      '<div class="muted">' + esc(message || "我们正在升级服务，请稍后再试。") + "</div>" +
      '<button class="btn mt12" data-act="retry-boot">重新加载</button>' +
      '<button class="btn ghost mt8" data-act="logout">退出登录</button></div>';
  }
  on("retry-boot", () => { location.reload(); });

  function registerSW() {
    if (!("serviceWorker" in navigator)) return;
    navigator.serviceWorker.register("/sw.js").then((reg) => {
      reg.addEventListener("updatefound", () => {
        const worker = reg.installing;
        if (!worker) return;
        worker.addEventListener("statechange", () => {
          if (worker.state === "installed" && navigator.serviceWorker.controller) {
            toast("发现新版本，刷新后生效");
          }
        });
      });
    }).catch(() => { /* 忽略（http 环境不支持） */ });
  }

  // 恢复未提交的模考（刷新页面后）
  try {
    const saved = sessionStorage.getItem("exam_state");
    if (saved) {
      const data = JSON.parse(saved);
      if (data.session && data.questions && data.questions.length) {
        state.exam.session = data.session;
        state.exam.questions = data.questions;
        state.exam.answers = data.answers || {};
        state.exam.expiresAt = data.expiresAt || 0;
        state.exam.limit = data.limit || 0;
        state.exam.startedAt = data.startedAt || Date.now();
        state.exam.idx = Math.min(data.idx || 0, data.questions.length - 1);
      }
    }
  } catch (e) { /* 忽略 */ }

  boot();
})();
