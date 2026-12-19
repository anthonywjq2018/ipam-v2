/* ============================================================
 * Nebula IPAM — 前端单页应用（原生 JS，无外部依赖）
 * ============================================================ */
"use strict";

/* ---------------- 基础工具 ---------------- */
const $ = (s, p) => (p || document).querySelector(s);
const $$ = (s, p) => Array.from((p || document).querySelectorAll(s));

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g,
    c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function h(html) {
  const t = document.createElement("template");
  t.innerHTML = html.trim();
  return t.content.firstElementChild;
}

function fmtDT(s) {
  if (!s) return "—";
  const d = new Date(String(s).replace(" ", "T"));
  if (isNaN(d.getTime())) return String(s);
  const p = n => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function fmtMac(m) {
  if (!m) return "—";
  const clean = String(m).replace(/[^0-9a-fA-F]/g, "");
  if (clean.length !== 12) return m;
  return (clean.match(/../g) || []).join(":").toUpperCase();
}

function toast(msg, type = "info") {
  const root = $("#toast-root");
  const icon = type === "success" ? "✓" : type === "error" ? "✕" : "ℹ";
  const t = h(`<div class="toast ${type}"><em>${icon}</em><span>${esc(msg)}</span></div>`);
  root.appendChild(t);
  setTimeout(() => {
    t.style.opacity = "0";
    t.style.transform = "translateX(16px)";
    setTimeout(() => t.remove(), 260);
  }, 3400);
}

function debounce(fn, ms) {
  let t;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}

/* ---------------- 状态与 API ---------------- */
const store = {
  get token() { return localStorage.getItem("ipam_token") || ""; },
  set token(v) { v ? localStorage.setItem("ipam_token", v) : localStorage.removeItem("ipam_token"); },
  get user() {
    try { return JSON.parse(localStorage.getItem("ipam_user") || "null"); }
    catch (e) { return null; }
  },
  set user(v) { v ? localStorage.setItem("ipam_user", JSON.stringify(v)) : localStorage.removeItem("ipam_user"); },
};

const roleOf = () => (store.user && store.user.role) || "admin";
const isAdmin = () => roleOf() === "admin";
const canOperate = () => ["admin", "operator"].includes(roleOf());
const ROLE_TEXT = { admin: "管理员", operator: "操作员", viewer: "只读" };

async function api(path, { method = "GET", body, silent = false } = {}) {
  const headers = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (store.token) headers["Authorization"] = "Bearer " + store.token;
  let res;
  try {
    res = await fetch(path, { method, headers, body: body !== undefined ? JSON.stringify(body) : undefined });
  } catch (e) {
    if (!silent) toast("无法连接服务器，请检查网络", "error");
    throw e;
  }
  let data = null;
  try { data = await res.json(); } catch (e) { /* ignore */ }
  if (!res.ok) {
    const code = data && data.code;
    const detail = data && (typeof data.detail === "string" ? data.detail : (data.detail && data.detail.message));
    const msg = detail || "请求失败（" + res.status + "）";
    if (res.status === 401) {
      store.token = "";
      store.user = null;
      if (location.hash !== "#/login") location.hash = "#/login";
    } else if (code === "PWD_CHANGE_REQUIRED") {
      if (location.hash !== "#/change-password") location.hash = "#/change-password";
    } else if (code === "STORAGE_SETUP_REQUIRED") {
      if (location.hash !== "#/storage") location.hash = "#/storage";
    } else if (code === "MAINTENANCE") {
      if (!silent) toast(msg, "info");
    } else if (!silent) {
      toast(msg, "error");
    }
    throw Object.assign(new Error(msg), { code, status: res.status });
  }
  return data;
}

/* 带登录态下载文件。window.open / <a href> 直接打开接口不会带 Authorization 头，
   只会得到 401 的 JSON；统一用 fetch 取回文件再触发保存 */
async function downloadFile(path, filename) {
  const headers = {};
  if (store.token) headers["Authorization"] = "Bearer " + store.token;
  const res = await fetch(path, { headers });
  if (!res.ok) {
    let msg = "下载失败（" + res.status + "）";
    try {
      const data = await res.json();
      if (data && typeof data.detail === "string") msg = data.detail;
    } catch (e) { /* 响应不是 JSON，保留默认提示 */ }
    if (res.status === 401) {
      store.token = "";
      store.user = null;
      location.hash = "#/login";
    }
    throw new Error(msg);
  }
  const a = document.createElement("a");
  a.href = URL.createObjectURL(await res.blob());
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

/* ---------------- 弹窗 ---------------- */
function closeModal() {
  const m = $("#modal-root .modal-mask");
  if (m) m.remove();
}

function openModal({ title, body, footer, wide }) {
  closeModal();
  const mask = h(`<div class="modal-mask"><div class="modal ${wide ? "modal-wide" : ""}">
    <div class="modal-head"><h3>${esc(title)}</h3><button class="modal-x" title="关闭">✕</button></div>
    <div class="modal-body"></div><div class="modal-foot"></div></div></div>`);
  const bodyEl = mask.querySelector(".modal-body");
  if (typeof body === "string") bodyEl.innerHTML = body;
  else if (body) bodyEl.appendChild(body);
  const footEl = mask.querySelector(".modal-foot");
  if (Array.isArray(footer) && footer.length) footer.forEach(b => footEl.appendChild(b));
  else footEl.remove();
  /* 点遮罩关闭:按下和松开都落在遮罩上才算一次。不用 mousedown 直接关——双击按钮 / 拓扑节点时,
     第二次按下会落在刚出现的遮罩上,弹窗一闪就被关掉。所以打开后 600ms 内(比系统的双击间隔 500ms
     略长)按在遮罩上的点击一律忽略;之后只要点击间隔不超过 600ms 就继续忽略(连点算一个动作) */
  const openedAt = performance.now();
  let downOnMask = false, downAt = 0, ignoredAt = 0;
  mask.addEventListener("pointerdown", e => {
    downOnMask = e.target === mask;
    downAt = performance.now();
    if (downOnMask && (downAt - openedAt < 600 || downAt - ignoredAt < 600)) ignoredAt = downAt;
  });
  mask.addEventListener("click", e => {
    if (e.target === mask && downOnMask && downAt !== ignoredAt) closeModal();
  });
  mask.querySelector(".modal-x").onclick = closeModal;
  $("#modal-root").appendChild(mask);
  return { close: closeModal, root: mask, body: bodyEl };
}

function confirmDialog(message, { title = "确认操作", okText = "确定", danger = true } = {}) {
  return new Promise(resolve => {
    const cancel = h(`<button class="btn btn-ghost">取消</button>`);
    const ok = h(`<button class="btn ${danger ? "btn-danger" : "btn-primary"}">${esc(okText)}</button>`);
    const m = openModal({
      title,
      body: `<p class="confirm-text">${esc(message)}</p>`,
      footer: [cancel, ok],
    });
    cancel.onclick = () => { m.close(); resolve(false); };
    ok.onclick = () => { m.close(); resolve(true); };
  });
}

function promptDialog(message, value = "") {
  return new Promise(resolve => {
    const cancel = h(`<button class="btn btn-ghost">取消</button>`);
    const ok = h(`<button class="btn btn-primary">确定</button>`);
    const m = openModal({
      title: "输入",
      body: `<p class="confirm-text">${esc(message)}</p>
        <div class="field" style="margin-top:10px"><input class="input" id="prompt-input" value="${esc(value)}"></div>`,
      footer: [cancel, ok],
    });
    const input = $("#prompt-input", m.root);
    input.focus();
    input.addEventListener("keydown", e => { if (e.key === "Enter") { m.close(); resolve(input.value); } });
    cancel.onclick = () => { m.close(); resolve(null); };
    ok.onclick = () => { m.close(); resolve(input.value); };
  });
}

/* ---------------- SVG 图标 ---------------- */
const ICONS = {
  dash: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/></svg>`,
  grid: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><line x1="9" y1="3" x2="9" y2="21"/><line x1="15" y1="3" x2="15" y2="21"/><line x1="3" y1="9" x2="21" y2="9"/><line x1="3" y1="15" x2="21" y2="15"/></svg>`,
  switch: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="4" width="20" height="7" rx="2"/><rect x="2" y="13" width="20" height="7" rx="2"/><line x1="6" y1="7.5" x2="6" y2="7.5"/><line x1="6" y1="16.5" x2="6" y2="16.5"/><line x1="10" y1="7.5" x2="10" y2="7.5"/><line x1="10" y1="16.5" x2="10" y2="16.5"/></svg>`,
  gear: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h0a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51h0a1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v0a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>`,
  node: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="4" width="16" height="16" rx="3"/><rect x="9" y="9" width="6" height="6" rx="1"/></svg>`,
  wifi: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12.55a11 11 0 0 1 14.08 0"/><path d="M1.42 9a16 16 0 0 1 21.16 0"/><path d="M8.53 16.11a6 6 0 0 1 6.95 0"/><line x1="12" y1="20" x2="12" y2="20"/></svg>`,
  pulse: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/></svg>`,
  doc: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="13" y2="17"/></svg>`,
  key: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 2l-2 2m-7.61 7.61a5.5 5.5 0 1 1-7.778 7.778 5.5 5.5 0 0 1 7.777-7.777zm0 0L15.5 7.5m0 0l3 3L22 7l-3-3m-3.5 3.5L19 4"/></svg>`,
};

/* ---------------- Tooltip ---------------- */
const tipEl = () => $("#tooltip");
function showTooltip(x, y, html) {
  const t = tipEl();
  t.innerHTML = html;
  t.style.display = "block";
  const r = t.getBoundingClientRect();
  let left = x + 16, top = y + 18;
  if (left + r.width > innerWidth - 10) left = x - r.width - 14;
  if (top + r.height > innerHeight - 10) top = y - r.height - 14;
  t.style.left = Math.max(8, left) + "px";
  t.style.top = Math.max(8, top) + "px";
}
function hideTooltip() { tipEl().style.display = "none"; }

const STATUS_TEXT = { free: "空闲", in_use: "在线占用", offline: "离线", registered: "已登记", reserved: "已保留", special: "网络/广播地址" };
const STATUS_CLASS = { free: "neu", in_use: "ok", offline: "err", registered: "info", reserved: "warn", special: "neu" };
const STATUS_TT_COLOR = { free: "#93a5c4", in_use: "#34d399", offline: "#ef4444", registered: "#60a5fa", reserved: "#fbbf24", special: "#64748b" };

/* ============================================================
 * 路由
 * ============================================================ */
window.addEventListener("hashchange", route);
document.addEventListener("DOMContentLoaded", route);
document.addEventListener("keydown", e => { if (e.key === "Escape") { closeModal(); hideTooltip(); } });

async function route() {
  closeModal();
  hideTooltip();
  const hash = location.hash || "#/";

  /* 统一门户 SSO 入口:#/sso?ticket=xxx → 换本系统 token 后进入仪表盘 */
  if (hash.startsWith("#/sso")) {
    const m = hash.match(/ticket=([^&]+)/);
    if (m) {
      try {
        const r = await api("/api/auth/sso", { method: "POST",
          body: { ticket: decodeURIComponent(m[1]) }, silent: true });
        store.token = r.token;
        toast("已通过统一门户登录为 " + r.username, "success");
      } catch (e) { /* toast 已弹,落到常规登录 */ }
    }
    location.hash = "#/app/dashboard";
    return;
  }

  if (hash === "#/storage") return viewStorage();
  if (hash === "#/login") return viewLogin();
  if (hash === "#/change-password") return viewChangePassword();
  if (hash.startsWith("#/app/")) {
    if (!store.token) { location.hash = "#/login"; return; }
    return routeApp(hash);
  }
  /* 根路径：默认已使用本地 SQLite，直接按登录态分流 */
  location.replace(store.token ? "#/app/dashboard" : "#/login");
}

async function routeApp(hash) {
  /* 会话校验 + 强制改密 + 存储方案选择检查 */
  try {
    const me = await api("/api/auth/me", { silent: true });
    if (me.must_change_password) { location.hash = "#/change-password"; return; }
    if (!me.storage_chosen) { location.hash = "#/storage"; return; }
    store.user = Object.assign({}, store.user, me);
  } catch (e) { return; }

  let match;
  if (hash === "#/app/dashboard") return viewDashboard();
  if (hash === "#/app/subnets") return viewSubnets();
  if (hash === "#/app/switches") return viewSwitches();
  if (hash === "#/app/topology") return viewTopology();
  if (hash === "#/app/governance") return viewGovernance();
  if (hash === "#/app/hosts") return viewHosts();
  if (hash === "#/app/reports") return viewReports();
  if (hash === "#/app/settings") return viewSettings();
  if ((match = hash.match(/^#\/app\/subnet\/(\d+)(?:\?(.*))?$/)))
    return viewSubnetGrid(parseInt(match[1], 10), new URLSearchParams(match[2] || ""));
  location.hash = "#/app/dashboard";
}

function renderAuthCard(inner, width) {
  $("#app").innerHTML = `<div class="auth-wrap"><div class="auth-card" ${width ? `style="width:${width}px"` : ""}>${inner}</div></div>`;
}

/* __VIEWSTORAGE__ */
function viewStorage() {
  if (!store.token) { location.hash = "#/login"; return; }
  renderAuthCard(`
      <div class="auth-logo sc-logo">🗄</div>
      <h1>选择存储方案</h1>
      <p class="auth-sub">Nebula IPAM · 数据保存到哪里？</p>
      <div class="storage-cards">
        <div class="storage-card sel" id="sc-sqlite">
          <div class="sc-radio"></div>
          <div class="sc-icon si-sqlite">▣</div>
          <div class="sc-body">
            <b>本地 SQLite <span class="sc-tag">默认 · 推荐</span></b>
            <p>零配置，数据保存在服务器本地文件，开箱即用，适合个人与小规模团队。</p>
          </div>
        </div>
        <div class="storage-card" id="sc-mysql">
          <div class="sc-radio"></div>
          <div class="sc-icon si-mysql">SQL</div>
          <div class="sc-body">
            <b>MySQL 数据库 <span class="sc-tag alt">备选 · 集中部署</span></b>
            <p>适合多人协作与集中备份，需要 MySQL 5.7+，账号需有建库权限。</p>
          </div>
        </div>
      </div>
      <div id="mysql-form" class="mysql-form" style="display:none">
        <div class="field"><label>数据库主机</label><input class="input" id="db-host" value="127.0.0.1" placeholder="MySQL 服务器地址"></div>
        <div class="field-row">
          <div class="field"><label>端口</label><input class="input num" id="db-port" value="3306"></div>
          <div class="field"><label>用户名</label><input class="input" id="db-user" value="root"></div>
        </div>
        <div class="field"><label>密码</label><input class="input" id="db-pass" type="password" placeholder="数据库密码"></div>
        <div class="field"><label>库名</label><input class="input" id="db-name" value="ipam" placeholder="不存在时将自动创建"></div>
        <label style="display:flex;gap:8px;align-items:flex-start;margin-top:12px;font-size:12.5px;color:var(--muted);cursor:pointer">
          <input type="checkbox" id="db-migrate" checked style="margin-top:2px">
          <span>同时迁移当前 SQLite 的全部业务数据（交换机 / 子网 / ARP / 登记 / 端口备注 / 巡检报告 / 账号，逐表校验，失败自动留在 SQLite，推荐勾选）</span>
        </label>
      </div>
      <div style="display:flex;gap:10px;margin-top:20px">
        <button class="btn btn-ghost" id="db-test" style="flex:1;display:none">测试连接</button>
        <button class="btn btn-primary" id="db-save" style="flex:1.6">使用该方案并进入系统</button>
      </div>
      <div class="auth-foot">当前账号与密码会自动同步到所选存储 · 之后可在「系统设置」中随时切换</div>
    `, 600);

  let choice = "sqlite";
  const cards = { sqlite: $("#sc-sqlite"), mysql: $("#sc-mysql") };
  const pick = (t) => {
    choice = t;
    Object.keys(cards).forEach(k => cards[k].classList.toggle("sel", k === t));
    $("#mysql-form").style.display = t === "mysql" ? "" : "none";
    $("#db-test").style.display = t === "mysql" ? "" : "none";
  };
  cards.sqlite.onclick = () => pick("sqlite");
  cards.mysql.onclick = () => pick("mysql");

  const collect = () => ({
    type: "mysql",
    host: $("#db-host").value.trim(),
    port: parseInt($("#db-port").value, 10) || 3306,
    user: $("#db-user").value.trim(),
    password: $("#db-pass").value,
    database: $("#db-name").value.trim() || "ipam",
    migrate_data: $("#db-migrate") ? $("#db-migrate").checked : true,
  });

  $("#db-test").onclick = async () => {
    const btn = $("#db-test");
    const c = collect();
    if (!c.host || !c.user) { toast("请填写数据库主机与用户名", "error"); return; }
    btn.disabled = true; btn.textContent = "测试中…";
    try {
      const r = await api("/api/setup/test", { method: "POST", body: c });
      toast(r.database_exists ? "连接成功，数据库已存在，将复用该库" : "连接成功，数据库不存在，将自动创建", "success");
    } catch (e) { /* toast 已弹出 */ }
    btn.disabled = false; btn.textContent = "测试连接";
  };

  $("#db-save").onclick = async () => {
    const btn = $("#db-save");
    let body = { type: "sqlite" };
    if (choice === "mysql") {
      body = collect();
      if (!body.host || !body.user) { toast("请填写数据库主机与用户名", "error"); return; }
    }
    btn.disabled = true; btn.textContent = "保存中…";
    try {
      const r = await api("/api/setup/storage", { method: "POST", body });
      store.user = Object.assign({}, store.user, { storage_chosen: true });
      toast(choice === "mysql"
        ? (body.migrate_data ? "已切换到 MySQL,全部数据迁移完成" : "已切换到 MySQL 存储，账号同步完成")
        : "已使用本地 SQLite 存储", "success");
      setTimeout(() => { location.hash = "#/app/dashboard"; }, 600);
    } catch (e) {
      btn.disabled = false; btn.textContent = "使用该方案并进入系统";
    }
  };
}


/* ============================================================
 * 视图：登录
 * ============================================================ */
function viewLogin() {
  renderAuthCard(`
    <div class="auth-logo">◈</div>
    <h1>Nebula IPAM</h1>
    <p class="auth-sub">IP 地址管理中心</p>
    <div class="field"><label>用户名</label><input class="input" id="lg-user" placeholder="请输入用户名" autocomplete="username"></div>
    <div class="field"><label>密码</label><input class="input" id="lg-pass" type="password" placeholder="请输入密码" autocomplete="current-password"></div>
    <button class="btn btn-primary" id="lg-btn" style="width:100%;margin-top:8px;padding:12px">登 录</button>
    <div class="auth-tip">初始账号：admin ／ Admin@123（首次登录强制修改密码）</div>
    <div class="auth-foot">Nebula IPAM v1.16 · 在线升级 · 网络拓扑 · 端口接线表 · 全局搜索 · CSV 导入</div>
  `);

  const doLogin = async () => {
    const btn = $("#lg-btn");
    const username = $("#lg-user").value.trim();
    const password = $("#lg-pass").value;
    if (!username || !password) { toast("请输入用户名和密码", "error"); return; }
    btn.disabled = true; btn.textContent = "登录中…";
    try {
      const r = await api("/api/auth/login", { method: "POST", body: { username, password } });
      store.token = r.token;
      store.user = { username: r.username, role: r.role || "admin",
        must_change_password: r.must_change_password, storage_chosen: r.storage_chosen };
      if (r.must_change_password) {
        location.hash = "#/change-password";
      } else if (!r.storage_chosen) {
        location.hash = "#/storage";
      } else {
        location.hash = "#/app/dashboard";
      }
    } catch (e) {
      btn.disabled = false; btn.textContent = "登 录";
    }
  };
  $("#lg-btn").onclick = doLogin;
  $("#lg-pass").addEventListener("keydown", e => { if (e.key === "Enter") doLogin(); });
  $("#lg-user").focus();
}

/* ============================================================
 * 视图：修改密码（含首次登录强制）
 * ============================================================ */
function viewChangePassword() {
  if (!store.token) { location.hash = "#/login"; return; }
  const forced = !!(store.user && store.user.must_change_password);
  renderAuthCard(`
    <div class="auth-logo">🔒</div>
    <h1>${forced ? "首次登录" : "修改密码"}</h1>
    <p class="auth-sub">${forced ? "为确保安全，请先修改初始密码后再使用系统" : "定期更换密码更安全"}</p>
    <div class="field"><label>当前密码</label><input class="input" id="pw-old" type="password" placeholder="当前密码"></div>
    <div class="field"><label>新密码</label><input class="input" id="pw-new" type="password" placeholder="至少 8 位，需包含字母和数字"></div>
    <div class="field"><label>确认新密码</label><input class="input" id="pw-new2" type="password" placeholder="再次输入新密码"></div>
    <button class="btn btn-primary" id="pw-btn" style="width:100%;margin-top:8px;padding:12px">${forced ? "修改密码并进入系统" : "修改密码"}</button>
    ${forced ? "" : `<div class="auth-foot"><a href="javascript:location.hash='#/app/dashboard'">返回</a></div>`}
  `);

  $("#pw-btn").onclick = async () => {
    const old_password = $("#pw-old").value;
    const new_password = $("#pw-new").value;
    const confirm2 = $("#pw-new2").value;
    if (!old_password || !new_password) { toast("请填写完整", "error"); return; }
    if (new_password !== confirm2) { toast("两次输入的新密码不一致", "error"); return; }
    if (old_password === new_password) { toast("新密码不能与当前密码相同", "error"); return; }
    const btn = $("#pw-btn");
    btn.disabled = true; btn.textContent = "提交中…";
    try {
      await api("/api/auth/change-password", { method: "POST", body: { old_password, new_password } });
      store.user = Object.assign({}, store.user, { must_change_password: false });
      toast("密码修改成功", "success");
      const go = store.user.storage_chosen ? "#/app/dashboard" : "#/storage";
      setTimeout(() => { location.hash = go; }, 500);
    } catch (e) {
      btn.disabled = false; btn.textContent = forced ? "修改密码并进入系统" : "修改密码";
    }
  };
}

/* ============================================================
 * 主布局
 * ============================================================ */
function buildShell(active) {
  const navItems = [
    { id: "dashboard", href: "#/app/dashboard", label: "仪表盘", icon: ICONS.dash },
    { id: "switches", href: "#/app/switches", label: "交换机管理", icon: ICONS.switch },
    { id: "topology", href: "#/app/topology", label: "网络拓扑", icon: ICONS.node },
    { id: "subnets", href: "#/app/subnets", label: "子网管理", icon: ICONS.grid },
    { id: "governance", href: "#/app/governance", label: "数据治理", icon: ICONS.doc },
    { id: "hosts", href: "#/app/hosts", label: "主机监控", icon: ICONS.wifi },
    { id: "reports", href: "#/app/reports", label: "巡检报告", icon: ICONS.pulse },
    // 操作员 / 只读用户进不了「系统设置」，改自己密码的入口单独给一个
    ...(isAdmin() ? [{ id: "settings", href: "#/app/settings", label: "系统设置", icon: ICONS.gear }]
                  : [{ id: "password", href: "#/change-password", label: "修改密码", icon: ICONS.key }]),
  ];
  const u = store.user || {};
  $("#app").innerHTML = `
  <div class="layout">
    <aside class="sidebar">
      <div class="brand">
        <div class="brand-icon">◈</div>
        <div><div class="brand-name">Nebula IPAM</div><div class="brand-sub">IP 地址管理中心</div></div>
      </div>
      <div class="side-search">
        <input class="input" id="g-search" placeholder="搜索 IP / MAC / 使用人…" autocomplete="off">
        <div id="g-search-drop" class="g-drop hidden"></div>
      </div>
      <nav class="nav">
        ${navItems.map(n => `<a class="nav-item ${n.id === active ? "active" : ""}" href="${n.href}">${n.icon}<span>${n.label}</span></a>`).join("")}
      </nav>
      <div class="side-foot">
        <div class="avatar">${esc((u.username || "?").charAt(0).toUpperCase())}</div>
        <div class="side-user"><b>${esc(u.username || "")}</b><span>${esc(ROLE_TEXT[roleOf()] || roleOf())}</span></div>
        <button class="icon-btn" id="btn-logout" title="退出登录">⏻</button>
      </div>
    </aside>
    <main class="main" id="page"></main>
  </div>`;
  $("#btn-logout").onclick = async () => {
    if (await confirmDialog("确定要退出登录吗？", { title: "退出登录", okText: "退出", danger: false })) {
      store.token = "";
      store.user = null;
      location.hash = "#/login";
    }
  };
  setupGlobalSearch();
  return $("#page");
}

/* ---- 全局搜索:侧边栏搜索框 → 结果浮层 → 跳转网格并高亮 ---- */
function setupGlobalSearch() {
  const input = $("#g-search"), drop = $("#g-search-drop");
  if (!input) return;
  const doSearch = debounce(async () => {
    const q = input.value.trim();
    if (q.length < 2) { drop.classList.add("hidden"); return; }
    try {
      const r = await api("/api/search?q=" + encodeURIComponent(q));
      const items = r.items || [];
      if (!items.length) {
        drop.innerHTML = `<div class="g-drop-empty">无匹配结果</div>`;
      } else {
        drop.innerHTML = `<div class="g-drop-head">匹配 ${r.total} 条 · 点击跳转网格</div>` +
          items.map(i => `<div class="g-item" data-ip="${esc(i.ip)}" data-sid="${i.subnet.id}">
            <span class="mono g-ip">${esc(i.ip)}</span>
            <span class="badge ${i.online === false ? "err" : "ok"}">${i.online === false ? "离线" : "在线"}</span>
            ${i.vendor ? `<span class="g-vendor">${esc(i.vendor)}</span>` : ""}
            ${i.hostname ? `<span class="g-name">${esc(i.hostname)}</span>` : ""}
            ${i.matched_field ? `<span class="g-name">${esc(i.matched_field)}</span>` : ""}
            <span class="g-subnet">${esc(i.subnet.name)} · ${esc(i.subnet.cidr)}</span>
          </div>`).join("");
      }
      drop.classList.remove("hidden");
      $$(".g-item", drop).forEach(el => {
        el.onclick = () => {
          _pendingHighlight = el.dataset.ip;
          location.hash = "#/app/subnet/" + el.dataset.sid;
          drop.classList.add("hidden");
          input.value = "";
        };
      });
    } catch (e) { /* 忽略 */ }
  }, 250);
  input.addEventListener("input", doSearch);
  input.addEventListener("focus", () => { if (input.value.trim().length >= 2) doSearch(); });
  document.addEventListener("click", e => {
    if (!e.target.closest(".side-search")) drop.classList.add("hidden");
  });
}

function pageHead(title, sub, actionsHtml) {
  return `<div class="page-head">
    <div><h2>${title}</h2><div class="sub">${sub || ""}</div></div>
    <div class="page-actions">${actionsHtml || ""}</div>
  </div>`;
}

/* ============================================================
 * 视图：仪表盘
 * ============================================================ */
async function viewDashboard() {
  const page = buildShell("dashboard");
  let s, al, mc;
  try {
    [s, al, mc] = await Promise.all([
      api("/api/stats"), api("/api/stats/alerts"), api("/api/stats/mac-changes")]);
  }
  catch (e) { return; }
  const t = s.totals || {};
  const occ = t.usable ? Math.round((t.used / t.usable) * 1000) / 10 : 0;

  const cards = [
    { label: "子网", value: s.subnet_count, icon: ICONS.grid, cls: "c-cyan", sub: "已添加的网段" },
    { label: "交换机", value: s.switch_count, icon: ICONS.switch, cls: "c-violet", sub: "ARP 采集设备" },
    { label: "ARP 表项", value: s.arp_entry_count, icon: ICONS.wifi, cls: "c-blue", sub: "最近采集到的地址" },
    { label: "IP 利用率", value: occ + "%", icon: ICONS.pulse, cls: "c-green", sub: `已用 ${t.used || 0} / 可用 ${t.usable || 0}` },
  ];

  /* —— 运行告警：IP 冲突 + 已登记设备离线 + 端口状态变化 —— */
  const nConflict = (al.counts && al.counts.conflicts) || 0;
  const nOffline = (al.counts && al.counts.offline) || 0;
  const nPortEv = (al.counts && al.counts.port_events) || 0;
  let alertHtml;
  if (!nConflict && !nOffline && !nPortEv) {
    alertHtml = `<div class="card alert-card ok">
      <div class="alert-title"><span class="alert-dot ok">✓</span>运行告警</div>
      <div class="alert-body-ok">一切正常 · 无 IP 冲突，已登记设备均在线，端口无状态变化</div>
    </div>`;
  } else {
    const jump = subnet => subnet
      ? `onclick="location.hash='#/app/subnet/${subnet.id}'" style="cursor:pointer" title="查看网格"`
      : "";
    const conflictRows = (al.conflicts || []).map(x => `
      <div class="alert-item bad" ${jump(x.subnet)}>
        <span class="alert-flag">⚠ 冲突</span>
        <span class="mono">${esc(x.ip)}</span>
        <span class="alert-detail">${x.macs.map(m =>
          `${esc(m.vendor || "未知厂商")} <span class="mono">${fmtMac(m.mac)}</span>（${esc((m.switches || []).join("、"))}）`).join("；")}</span>
      </div>`).join("");
    const offlineRows = (al.offline || []).map(x => `
      <div class="alert-item warn" ${jump(x.subnet)}>
        <span class="alert-flag">↓ 离线</span>
        <span class="mono">${esc(x.ip)}</span>
        <span class="alert-detail">${esc(x.hostname || x.description || "已登记设备")}
          · 最近在线 ${fmtDT(x.last_seen_at)}（已离线 ${x.offline_hours >= 24
            ? Math.round(x.offline_hours / 24) + " 天"
            : Math.round(x.offline_hours) + " 小时"}）</span>
      </div>`).join("");
    const portRows = (al.port_events || []).map(x => `
      <div class="alert-item warn">
        <span class="alert-flag">⇅ 端口</span>
        <span class="mono">${esc(x.ifname)}</span>
        <span class="alert-detail">${x.new_link === "down" ? "断开(down)" : "恢复(up)"}
          ${esc(x.remark ? "· " + x.remark : "")} · ${esc(x.switch_name || "")}
          · ${fmtDT(x.occurred_at)}</span>
      </div>`).join("");
    alertHtml = `<div class="card alert-card bad">
      <div class="alert-title"><span class="alert-dot bad">⚠</span>运行告警
        <span class="alert-cnt">冲突 ${nConflict} · 离线 ${nOffline} · 端口 ${nPortEv}</span></div>
      ${nConflict ? `<div class="alert-sep">IP 冲突（同一地址被多台设备占用）</div>${conflictRows}` : ""}
      ${nOffline ? `<div class="alert-sep">已登记设备离线（曾在线，最近采集未见）</div>${offlineRows}` : ""}
      ${nPortEv ? `<div class="alert-sep">端口状态变化（最近 24 小时${nPortEv > 10 ? "，显示最新 10 条" : ""}）</div>${portRows}` : ""}
    </div>`;
  }

  /* —— 改 IP 提醒：同一 MAC 在两次采集间换了 IP（需手动确认） —— */
  const mcJump = item => item.subnet
    ? `onclick="location.hash='#/app/subnet/${item.subnet.id}'" title="查看网格" style="cursor:pointer"`
    : "";
  const renderMc = data => {
    const items = (data && data.items) || [];
    const rows = items.map(x => `
      <div class="ntf-item mc-row" data-id="${x.id}">
        <span class="ntf-flag mc">⇄ 改IP</span>
        <span class="ntf-text"><b class="mono">${esc(x.old_ip)}</b> → <b class="mono">${esc(x.new_ip)}</b>
          ${esc(x.remark ? "· " + x.remark : "")}
          <span class="ntf-meta">— ${fmtMac(x.mac)} · ${esc(x.vendor || "未知厂商")} · ${esc(x.switch_name || "")}</span></span>
        <span class="ntf-time">${fmtDT(x.occurred_at)}</span>
        <button class="btn btn-ghost btn-sm mc-ok" data-id="${x.id}">确认</button>
      </div>`).join("");
    const n = (data && data.counts && data.counts.pending) || 0;
    return `<div class="card ntf-card" id="mc-card">
      <div class="alert-title"><span class="alert-dot ${n ? "bad" : "ok"}">${n ? "⇄" : "✓"}</span>改 IP 提醒
        <span class="alert-cnt" style="color:var(--muted);background:var(--panel-2);border-color:var(--border)">待确认 ${n} 条</span></div>
      ${rows || `<div class="empty" style="padding:18px"><p>未发现终端私改 IP 地址</p><small>同一网卡在两次采集之间更换 IP 地址时会在此提醒，需人工确认</small></div>`}
    </div>`;
  };
  const mcHtml = renderMc(mc);

  const occRows = (s.subnets || []).map(x => {
    const pct = x.usable ? Math.round((x.used / x.usable) * 100) : 0;
    const cls = pct >= 85 ? "crit" : pct >= 60 ? "warn" : "";
    return `<div class="occ-row">
      <div class="occ-top"><b>${esc(x.name)}</b><span class="mono">${esc(x.cidr)} · ${x.used}/${x.usable}</span></div>
      <div class="progress"><i class="${cls}" style="width:${pct}%"></i></div>
    </div>`;
  }).join("") || `<div class="empty" style="padding:20px"><p>暂无子网，请先添加</p></div>`;

  const logs = (s.recent_collects || []).map(l => `
    <tr>
      <td class="mono">${esc(fmtDT(l.created_at))}</td>
      <td>${esc(l.switch_name || "—")}</td>
      <td><span class="badge ${l.ok ? "ok" : "err"}">${l.ok ? "成功" : "失败"}</span></td>
      <td class="num">${l.ok ? l.entry_count : "—"}</td>
      <td class="num">${l.duration_ms} ms</td>
      <td style="max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(l.message || "")}">${esc(l.message || "—")}</td>
    </tr>`).join("") || `<tr><td colspan="6" style="text-align:center;color:var(--dim);padding:26px">暂无采集记录</td></tr>`;

  page.innerHTML = `
    ${pageHead("仪表盘", "网络 IP 资源总览")}
    <div class="stat-grid">
      ${cards.map(c => `<div class="stat-card">
        <div class="stat-icon ${c.cls}">${c.icon}</div>
        <div><div class="stat-value num">${c.value}</div><div class="stat-label">${c.label}</div><div class="stat-sub">${c.sub}</div></div>
      </div>`).join("")}
    </div>
    ${mcHtml}
    <div class="dash-grid" id="alert-ntf-grid">
      ${alertHtml}
      <div class="card ntf-card">
        <div class="alert-title"><span class="alert-dot">⇅</span>设备上下线通知
          <span class="alert-cnt" style="color:var(--muted);background:var(--panel-2);border-color:var(--border)">最近 24 小时</span></div>
        <div id="ntf-list">加载中…</div>
        <div class="pager" id="ntf-pager"></div>
      </div>
    </div>
    <div class="dash-grid">
      <div class="card"><h3>子网占用排行</h3>${occRows}</div>
      <div class="card"><h3>最近采集记录</h3>
        <div class="table-wrap"><table class="table">
          <thead><tr><th>时间</th><th>交换机</th><th>结果</th><th>ARP 条目</th><th>耗时</th><th>信息</th></tr></thead>
          <tbody>${logs}</tbody>
        </table></div>
      </div>
    </div>`;

  /* —— 上下线通知：最近 24 小时,每页 10 条分页 —— */
  const loadNtf = async p => {
    const listEl = $("#ntf-list"), pagerEl = $("#ntf-pager");
    if (!listEl) return;
    try {
      const nt = await api(`/api/stats/notifications?page=${p}&size=10`);
      const jump = item => item.subnet
        ? `onclick="location.hash='#/app/subnet/${item.subnet.id}'" style="cursor:pointer" title="查看网格"` : "";
      listEl.innerHTML = (nt.items || []).map(x => `
        <div class="ntf-item" ${jump(x)}>
          <span class="ntf-flag ${x.event === "online" ? "on" : "off"}">${x.event === "online" ? "↑ 上线" : "↓ 离线"}</span>
          <span class="ntf-text"><b class="mono">${esc(x.ip)}</b>
            ${esc(x.remark ? "· " + x.remark : "")}
            <span class="ntf-meta">— ${esc(x.switch_name || "未知交换机")}</span></span>
          <span class="ntf-time">${x.event === "online" ? "最近上线" : "最近离线"} ${fmtDT(x.occurred_at)}</span>
        </div>`).join("") ||
        `<div class="empty" style="padding:18px"><p>最近 24 小时无上下线事件</p></div>`;
      pagerEl.innerHTML = `<span>共 ${nt.total} 条 · 第 ${nt.page}/${nt.pages || 1} 页</span>
        <div class="pg-btns">
          <button class="btn btn-ghost btn-sm" id="ntf-prev" ${nt.page <= 1 ? "disabled" : ""}>上一页</button>
          <button class="btn btn-ghost btn-sm" id="ntf-next" ${nt.page >= (nt.pages || 1) ? "disabled" : ""}>下一页</button>
        </div>`;
      const prev = $("#ntf-prev"), next = $("#ntf-next");
      if (prev) prev.onclick = () => loadNtf(nt.page - 1);
      if (next) next.onclick = () => loadNtf(nt.page + 1);
    } catch (e) { listEl.innerHTML = `<div class="empty" style="padding:18px"><p>通知加载失败</p></div>`; }
  };
  loadNtf(1);

  /* —— 改 IP 提醒:手动确认 —— */
  $$("#mc-card .mc-ok").forEach(btn => {
    btn.onclick = async ev => {
      ev.stopPropagation();
      const id = btn.dataset.id;
      btn.disabled = true;
      try {
        await api(`/api/stats/mac-changes/${id}/confirm`, { method: "POST" });
        toast("已确认,该记录不再提示", "success");
        const row = btn.closest(".mc-row");
        if (row) row.remove();
        const left = $$("#mc-card .mc-row").length;
        const cnt = $("#mc-card .alert-cnt");
        if (cnt) cnt.textContent = `待确认 ${left} 条`;
        if (!left) {
          const card = $("#mc-card");
          if (card) card.outerHTML = renderMc({ items: [], counts: { pending: 0 } });
        }
      } catch (e) { btn.disabled = false; }
    };
  });
}

/* ============================================================
 * 视图：子网管理
 * ============================================================ */
async function viewSubnets() {
  const page = buildShell("subnets");
  page.innerHTML = pageHead("子网管理", "按交换机浏览 VLAN 与网段；每个 /24 网段以 16×16 网格展示",
    `<button class="btn btn-primary" id="btn-add-subnet">＋ 添加子网</button>`)
    + `<div class="card" id="sw-tree"></div><div class="card" id="sn-list"></div>`;
  $("#btn-add-subnet").onclick = () => openSubnetModal(null, loadAll);
  await loadAll();

  async function loadAll() {
    await Promise.all([loadTree(), loadList()]);
  }

  async function loadTree() {
    let tree;
    try { tree = await api("/api/subnets/tree"); }
    catch (e) { return; }
    const groups = (tree.switches || []).map(sw => {
      const vlanRows = sw.vlans.map(v => {
        const links = (v.subnets && v.subnets.length)
          ? v.subnets.map(s => `<a class="link-btn" href="#/app/subnet/${s.id}"
              title="查看网格">${esc(s.name)} · <span class="mono">${esc(s.cidr)}</span>（${s.matched}）网格视图</a>`).join("")
          : `<span style="color:var(--dim)">未纳入子网管理</span>`;
        return `<tr>
          <td>${v.vlan ? `<span class="badge info">VLAN ${esc(v.vlan)}</span>` : `<span class="badge neu">未识别</span>`}</td>
          <td class="num">${v.count}</td>
          <td style="display:flex;gap:14px;flex-wrap:wrap;align-items:center">
            ${links}
            ${v.unmanaged ? `<span style="font-size:12px;color:var(--dim)">另有 ${v.unmanaged} 个地址不在已登记网段内</span>` : ""}
          </td>
        </tr>`;
      }).join("") || `<tr><td colspan="3" style="text-align:center;color:var(--dim);padding:18px">尚无 ARP 数据，请先在「交换机管理」执行采集</td></tr>`;
      return `<div class="sw-group">
        <div class="sw-group-head">
          <b>${esc(sw.name)}</b>
          <span class="badge neu">${esc(sw.vendor_label)}</span>
          <span class="mono">${esc(sw.ip)}</span>
          <span style="color:var(--dim)">在线 ARP ${sw.arp_total} 条</span>
          <span class="badge ${sw.enabled ? "ok" : "err"}">${sw.enabled ? "启用" : "停用"}</span>
          ${sw.last_collect_at ? `<span class="badge ${sw.last_ok ? "ok" : "err"}">最近采集 ${fmtDT(sw.last_collect_at)}</span>` : ""}
        </div>
        <div class="table-wrap"><table class="table">
          <thead><tr><th style="width:110px">VLAN</th><th style="width:90px">在线地址数</th><th>关联网段</th></tr></thead>
          <tbody>${vlanRows}</tbody></table></div>
      </div>`;
    }).join("");

    const orphans = (tree.orphan_subnets || []).map(sn => `
      <tr>
        <td><b>${esc(sn.name)}</b></td>
        <td class="mono">${esc(sn.cidr)}</td>
        <td class="mono">${esc(sn.gateway || "—")}</td>
        <td><a class="link-btn" href="#/app/subnet/${sn.id}">网格视图</a></td>
      </tr>`).join("");

    const orphanHtml = orphans ? `<div class="sw-group">
      <div class="sw-group-head"><b>未关联交换机的子网</b>
        <span style="color:var(--dim)">ARP 数据中未出现这些网段的地址</span></div>
      <div class="table-wrap"><table class="table">
        <thead><tr><th>名称</th><th>网段</th><th>网关</th><th style="width:100px">操作</th></tr></thead>
        <tbody>${orphans}</tbody></table></div>
    </div>` : "";

    $("#sw-tree").innerHTML = groups || orphanHtml
      ? groups + orphanHtml
      : `<div class="empty"><div class="empty-icon">▦</div><p>还没有交换机数据<br>请先在「交换机管理」添加交换机并执行「采集」，然后这里会按交换机展示发现的 VLAN 与网段</p></div>`;
  }

  async function loadList() {
    let list;
    try { list = (await api("/api/subnets")).items || []; }
    catch (e) { return; }
    const rows = list.map(x => {
      const pct = x.usable ? Math.round((x.used / x.usable) * 100) : 0;
      const cls = pct >= 85 ? "crit" : pct >= 60 ? "warn" : "";
      return `<tr>
        <td><b>${esc(x.name)}</b></td>
        <td class="mono">${esc(x.cidr)}</td>
        <td class="mono">${esc(x.gateway || "—")}</td>
        <td style="min-width:170px">
          <div style="display:flex;align-items:center;gap:10px">
            <div class="progress" style="flex:1"><i class="${cls}" style="width:${pct}%"></i></div>
            <span class="num" style="white-space:nowrap">${x.used}/${x.usable} · ${pct}%</span>
          </div>
        </td>
        <td>${esc(x.description || "—")}</td>
        <td style="white-space:nowrap">
          <a class="link-btn" href="#/app/subnet/${x.id}">网格视图</a>
          <button class="link-btn act-export" data-id="${x.id}">导出 CSV</button>
          <button class="link-btn act-edit" data-id="${x.id}">编辑</button>
          <button class="link-btn danger act-del" data-id="${x.id}" data-name="${esc(x.name)}">删除</button>
        </td>
      </tr>`;
    }).join("") || `<tr><td colspan="6">
      <div class="empty"><div class="empty-icon">◫</div><p>还没有子网，点击右上角「添加子网」开始<br>（掩码支持 /20 ~ /24，每个 /24 块对应一个 16×16 网格）</p>
      <button class="btn btn-primary" onclick="document.getElementById('btn-add-subnet').click()">＋ 添加子网</button></div></td></tr>`;

    page.querySelector("#sn-list").innerHTML = `<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px">
        <h3 style="margin:0">全部子网</h3>
        <div>
          <button class="btn btn-ghost btn-sm" id="btn-import-csv">导入登记 CSV</button>
        </div></div><div class="table-wrap"><table class="table">
      <thead><tr><th>名称</th><th>网段</th><th>网关</th><th>IP 用量</th><th>描述</th><th style="width:210px">操作</th></tr></thead>
      <tbody>${rows}</tbody></table></div>`;
    $("#btn-import-csv").onclick = () => openImportModal(loadList);

    $$(".act-edit", page).forEach(b => b.onclick = async () => {
      const item = list.find(x => x.id == b.dataset.id);
      openSubnetModal(item, loadList);
    });
    $$(".act-del", page).forEach(b => b.onclick = async () => {
      if (await confirmDialog(`确定删除子网「${b.dataset.name}」？其下手工登记信息将一并删除（ARP 数据保留）。`)) {
        await api(`/api/subnets/${b.dataset.id}`, { method: "DELETE" });
        toast("子网已删除", "success");
        loadList();
      }
    });
    $$(".act-export", page).forEach(b => b.onclick = async () => {
      try {
        const res = await fetch(`/api/subnets/${b.dataset.id}/export`, { headers: { Authorization: "Bearer " + store.token } });
        if (!res.ok) { toast("导出失败", "error"); return; }
        const blob = await res.blob();
        const a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = `subnet-${b.dataset.id}.csv`;
        a.click();
        URL.revokeObjectURL(a.href);
      } catch (e) { toast("导出失败", "error"); }
    });
  }
}

function openSubnetModal(item, onSaved) {
  const isEdit = !!item;
  const cancel = h(`<button class="btn btn-ghost">取消</button>`);
  const ok = h(`<button class="btn btn-primary">${isEdit ? "保存" : "添加"}</button>`);
  const m = openModal({
    title: isEdit ? "编辑子网" : "添加子网",
    body: `
      <div class="field"><label>名称 *</label><input class="input" id="sn-name" value="${esc(item ? item.name : "")}" placeholder="如：办公网 / 服务器区"></div>
      <div class="field"><label>网段（CIDR）*</label><input class="input mono" id="sn-cidr" value="${esc(item ? item.cidr : "")}" placeholder="如 192.168.1.0/24" ${isEdit ? "disabled title=\"网段创建后不可修改\"" : ""}></div>
      <div class="field"><label>网关（可选）</label><input class="input mono" id="sn-gw" value="${esc(item ? item.gateway || "" : "")}" placeholder="如 192.168.1.1（网格中特殊标记）"></div>
      <div class="field"><label>描述（可选）</label><input class="input" id="sn-desc" value="${esc(item ? item.description || "" : "")}" placeholder="用途说明"></div>
      <div class="auth-tip" style="margin-top:4px">掩码支持 /20 ~ /24；超过 /24 的大网段将按每 256 个 IP 拆分为多个 16×16 网格展示。</div>`,
    footer: [cancel, ok],
  });
  cancel.onclick = closeModal;
  ok.onclick = async () => {
    const body = {
      name: $("#sn-name", m.body).value.trim(),
      cidr: $("#sn-cidr", m.body).value.trim(),
      gateway: $("#sn-gw", m.body).value.trim() || null,
      description: $("#sn-desc", m.body).value.trim() || null,
    };
    if (!body.name || !body.cidr) { toast("请填写名称和网段", "error"); return; }
    try {
      if (isEdit) await api(`/api/subnets/${item.id}`, { method: "PUT", body });
      else await api("/api/subnets", { method: "POST", body });
      toast(isEdit ? "已保存" : "子网已添加", "success");
      closeModal();
      onSaved && onSaved();
    } catch (e) { /* toast 已弹 */ }
  };
}

/* ============================================================
 * 视图：子网网格（16×16）
 * ============================================================ */
let _gridPage = null; /* 当前网格页数据（供弹窗使用） */
let _pendingHighlight = null; /* 全局搜索跳转后要高亮的 IP */
const VLAN_NONE = "__none__"; /* “未识别 VLAN”选项值（区别于“全部 VLAN”的空串） */

/* ============================================================
 * 视图:数据治理(设备明细在线完善 + 登记率 + 离线超期)
 * ============================================================ */
async function viewGovernance() {
  const page = buildShell("governance");
  page.innerHTML = pageHead("数据治理", "以行列形式完善全部设备的登记信息;点击表格单元格即可在线编辑",
    `<button class="btn btn-ghost" id="gov-export">⬇ 导出当前清单 CSV</button>`)
    + `<div id="gov-stats" style="margin-bottom:18px">加载中…</div>
       <div class="card" style="margin-bottom:18px;padding:12px 18px">
         <div class="toolbar-filters" style="gap:8px;flex-wrap:wrap">
           <select class="input" id="gov-subnet" title="按子网筛选"><option value="0">全部子网</option></select>
           <select class="input" id="gov-reg" title="登记状态">
             <option value="all">全部登记状态</option><option value="no">未登记</option><option value="yes">已登记</option>
           </select>
           <select class="input" id="gov-online" title="在线状态">
             <option value="all">全部在线状态</option><option value="up">在线</option><option value="down">离线</option>
           </select>
           <select class="input" id="gov-days" title="离线超过该天数才算超期">
             <option value="30">超期≥30天</option><option value="7">超期≥7天</option>
             <option value="14">超期≥14天</option><option value="60">超期≥60天</option>
             <option value="90">超期≥90天</option>
           </select>
           <button class="btn btn-ghost" id="gov-overdue-btn" title="筛选离线超期设备">筛离线超期</button>
           <input class="input" id="gov-kw" placeholder="搜索 IP / MAC / 主机名 / 使用人…" style="flex:1;min-width:170px">
         </div>
         <div class="muted" id="gov-hint" style="font-size:12px;margin-top:8px"></div>
       </div>
       <div class="card"><div id="gov-list">加载中…</div>
         <div class="pager" id="gov-pager"></div></div>`;

  const state = { p: 1, overdueOn: false };
  let subnets = [];
  let curFields = [];
  let curRows = [];

  const qs = () => {
    const parts = ["page=" + state.p, "size=20",
      "subnet_id=" + ($("#gov-subnet").value || 0),
      "reg=" + $("#gov-reg").value,
      "online=" + ($("#gov-online").value || "all")];
    if (state.overdueOn) parts.push("overdue_days=" + $("#gov-days").value);
    const kw = $("#gov-kw").value.trim();
    if (kw) parts.push("keyword=" + encodeURIComponent(kw));
    return parts.join("&");
  };

  const loadStats = async () => {
    try {
      const s = await api("/api/governance/stats?days=" + $("#gov-days").value);
      const t = s.totals;
      const cards = [
        { label: "设备总数", value: t.devices, sub: `在线 ${t.online} · 离线 ${t.offline}`, cls: "c-blue" },
        { label: "已登记", value: t.registered, sub: "含已登记/已保留", cls: "c-cyan" },
        { label: "登记率", value: t.rate + "%", sub: `未登记 ${t.unregistered} 台`, cls: t.rate >= 80 ? "c-green" : t.rate >= 40 ? "c-violet" : "c-violet" },
        { label: `离线超期(≥${t.overdue_days}天)`, value: t.offline_overdue, sub: "可筛选后批量核对回收", cls: t.offline_overdue ? "c-cyan" : "c-green" },
      ];
      $("#gov-stats").innerHTML = `<div class="stat-grid">${cards.map(c =>
        `<div class="stat-card"><div class="stat-icon ${c.cls}">${ICONS.doc}</div>
         <div><div class="stat-value num">${c.value}</div><div class="stat-label">${c.label}</div><div class="stat-sub">${c.sub}</div></div></div>`).join("")}</div>
        <div class="card" style="padding:12px 18px"><b style="font-size:13px">各子网登记率</b>
          <div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:8px 22px;margin-top:8px">
          ${(s.subnets || []).slice(0, 12).map(d => `<div class="occ-row">
            <div class="occ-top"><b>${esc(d.subnet.name)}</b>
              <span class="mono" style="font-size:11.5px;color:var(--dim)">${esc(d.subnet.cidr)} · ${d.registered}/${d.devices}${d.overdue ? ` · 超期${d.overdue}` : ""}</span></div>
            <div class="progress"><i class="${d.rate >= 80 ? "" : d.rate >= 40 ? "warn" : "crit"}" style="width:${d.rate}%"></i></div>
          </div>`).join("") || '<span class="muted">暂无数据</span>'}</div></div>`;
    } catch (e) { /* toast 已弹 */ }
  };

  const renderList = data => {
    curRows = data.items || [];
    const fd = curFields = data.fields || [];
    const rows = curRows.map(x => `
      <tr>
        <td class="mono"><b>${esc(x.ip)}</b></td>
        <td>${x.online ? '<span class="badge ok">在线</span>'
            : `<span class="badge err" title="最近在线 ${fmtDT(x.last_seen)}">离线${x.offline_days != null ? " " + Math.round(x.offline_days) + "天" : ""}</span>`}</td>
        <td style="font-size:12px;color:var(--muted)">${esc((x.subnet || {}).name || "—")}</td>
        <td class="mono" style="font-size:11.5px">${fmtMac(x.mac || "")}<div class="port-vendor">${esc(x.vendor || "")}</div></td>
        <td style="font-size:12px">${x.registered
          ? '<span class="badge info">已登记</span>' : '<span class="badge neu">未登记</span>'}</td>
        <td class="gov-edit" data-ip="${esc(x.ip)}" data-f="hostname" data-sid="${(x.subnet || {}).id || ""}"
            title="点击编辑;保存后自动登记">${esc(x.record.hostname || "＋")}</td>
        ${fd.map(f => `<td class="gov-edit" data-ip="${esc(x.ip)}" data-f="${esc(f.key)}" data-sid="${(x.subnet || {}).id || ""}"
            title="点击编辑">${esc((x.record.fields || {})[f.key] || "＋")}</td>`).join("")}
      </tr>`).join("") || `<tr><td colspan="${6 + fd.length}" style="text-align:center;color:var(--dim);padding:26px">没有符合条件的设备</td></tr>`;
    $("#gov-list").innerHTML = `<div class="table-wrap"><table class="table" style="font-size:13px">
      <thead><tr><th>IP 地址</th><th>状态</th><th>子网</th><th>MAC / 厂商</th><th>登记</th><th>主机名</th>
      ${fd.map(f => `<th>${esc(f.label)}</th>`).join("")}</tr></thead>
      <tbody>${rows}</tbody></table></div>`;
    $("#gov-pager").innerHTML = `<span>共 ${data.total} 台 · 第 ${data.page}/${data.pages || 1} 页</span>
      <div class="pg-btns">
        <button class="btn btn-ghost btn-sm" id="gov-prev" ${data.page <= 1 ? "disabled" : ""}>上一页</button>
        <button class="btn btn-ghost btn-sm" id="gov-next" ${data.page >= (data.pages || 1) ? "disabled" : ""}>下一页</button>
      </div>`;
    $("#gov-prev").onclick = () => { state.p--; load(); };
    $("#gov-next").onclick = () => { state.p++; load(); };
    bindEdits();
  };

  const load = async () => {
    const el = $("#gov-list");
    try {
      const data = await api("/api/governance/ips?" + qs());
      renderList(data);
      const parts = [];
      if (state.overdueOn) parts.push("离线超期筛选中(点「筛离线超期」取消)");
      parts.push("点击「主机名/字段」单元格在线完善,保存后自动标记为已登记");
      $("#gov-hint").textContent = parts.join(" · ");
    } catch (e) { if (el) el.innerHTML = `<div class="muted-box">加载失败</div>`; }
  };

  /* 行内编辑:回车保存 / Esc 取消(PATCH 为全量覆盖,带整行现值) */
  const bindEdits = () => {
    $$(".gov-edit").forEach(td => td.onclick = () => {
      if (td.querySelector("input")) return;
      const ip = td.dataset.ip, f = td.dataset.f, sid = parseInt(td.dataset.sid, 10);
      const row = curRows.find(x => x.ip === ip);
      if (!row || !sid) return;
      const hostname0 = row.record.hostname || "";
      const fields0 = Object.assign({}, row.record.fields || {});
      const isHost = f === "hostname";
      const cur = isHost ? hostname0 : (fields0[f] || "");
      const restore = () => { td.textContent = cur || "＋"; };
      td.innerHTML = `<input class="input" value="${esc(cur)}" style="width:100%;padding:3px 8px;font-size:12.5px">`;
      const input = td.querySelector("input");
      input.focus(); input.select();
      let done = false;
      const commit = async save => {
        if (done) return;
        done = true;
        const val = save ? input.value.trim() : null;
        if (val === null || val === cur) { restore(); return; }
        const body = {
          status: "registered",
          hostname: isHost ? val : hostname0,
          description: row.record.description || "",
          fields: Object.assign({}, fields0, isHost ? {} : { [f]: val }),
        };
        try {
          await api(`/api/subnets/${sid}/ips/${ip}`, { method: "PATCH", body });
          toast("已保存并登记", "success");
          load(); loadStats();
        } catch (e) { restore(); }
      };
      input.addEventListener("keydown", e => {
        if (e.key === "Enter") commit(true);
        else if (e.key === "Escape") commit(false);
        e.stopPropagation();
      });
      input.addEventListener("blur", () => commit(true));
    });
  };

  /* 初始化:子网下拉 + 事件 */
  try {
    const s = await api("/api/subnets");
    subnets = s.items || [];
    $("#gov-subnet").innerHTML = '<option value="0">全部子网</option>'
      + subnets.map(x => `<option value="${x.id}">${esc(x.name)} · ${esc(x.cidr)}</option>`).join("");
  } catch (e) { /* toast 已弹 */ }
  $("#gov-subnet").onchange = () => { state.p = 1; load(); loadStats(); };
  $("#gov-reg").onchange = () => { state.p = 1; load(); };
  $("#gov-online").onchange = () => { state.p = 1; load(); };
  $("#gov-days").onchange = () => { state.p = 1; loadStats(); if (state.overdueOn) load(); };
  $("#gov-kw").addEventListener("input", debounce(() => { state.p = 1; load(); }, 250));
  $("#gov-overdue-btn").onclick = () => {
    state.overdueOn = !state.overdueOn;
    $("#gov-online").value = "down";
    $("#gov-overdue-btn").classList.toggle("btn-primary", state.overdueOn);
    $("#gov-overdue-btn").classList.toggle("btn-ghost", !state.overdueOn);
    state.p = 1; load();
  };
  $("#gov-export").onclick = async () => {
    try {
      const res = await fetch("/api/governance/export?" + qs(), { headers: { Authorization: "Bearer " + store.token } });
      if (!res.ok) { toast("导出失败", "error"); return; }
      const blob = await res.blob();
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = "governance-" + (state.overdueOn ? "overdue-" : "") + new Date().toISOString().slice(0, 10) + ".csv";
      a.click();
      URL.revokeObjectURL(a.href);
      toast("清单已导出", "success");
    } catch (e) { toast("导出失败:" + e.message, "error"); }
  };
  await loadStats();
  await load();
}

/* ============================================================
 * 视图:巡检报告(自动/手动生成 + 查看 + 导出 HTML)
 * ============================================================ */
/* ============================================================
 * 视图:主机监控(导入 IP/端口/名称,tcping 探活)
 * ============================================================ */
async function viewHosts() {
  const page = buildShell("hosts");
  page.innerHTML = pageHead("主机监控", "导入主机列表(IP / 端口 / 名称),通过 TCP 连接探测(tcping)监控在线状态",
    `<button class="btn btn-ghost" id="mh-tpl">⬇ 模板</button>
     <button class="btn btn-ghost" id="mh-imp-btn">⬆ 导入 CSV</button>
     <input type="file" id="mh-file" accept=".csv,text/csv" style="display:none">
     <button class="btn btn-primary" id="mh-check">⟳ 立即检测</button>`)
    + `<div class="card" style="margin-bottom:18px;padding:12px 18px">
        <div style="display:flex;gap:12px;flex-wrap:wrap;align-items:flex-end">
          <div class="field" style="min-width:130px"><label>定时检测</label>
            <select class="input" id="mh-enabled">
              <option value="1">启用</option><option value="0">停用</option>
            </select></div>
          <div class="field" style="width:140px"><label>间隔（分钟）</label>
            <input class="input num" id="mh-interval" value="5"></div>
          <button class="btn btn-primary" id="mh-save">保存</button>
          <button class="btn btn-ghost" id="mh-add">＋ 添加主机</button>
          <button class="btn btn-ghost" id="mh-clear" style="color:var(--red)">清空全部</button>
          <span class="muted" id="mh-last" style="font-size:12px"></span>
          <input class="input" id="mh-kw" placeholder="搜索 IP / 名称…" style="flex:1;min-width:150px;margin-left:auto">
          <select class="input" id="mh-status" style="width:110px">
            <option value="all">全部状态</option><option value="up">在线</option><option value="down">离线</option>
          </select>
        </div>
        <div class="muted" id="mh-sum" style="font-size:12.5px;margin-top:8px"></div>
      </div>
      <div class="card"><div id="mh-list">加载中…</div>
        <div class="pager" id="mh-pager"></div></div>`;

  let pageNo = 1;
  let curRows = [];

  const load = async () => {
    try {
      const kw = $("#mh-kw").value.trim();
      const data = await api(`/api/hosts?page=${pageNo}&size=20&status=${$("#mh-status").value}`
        + (kw ? `&keyword=${encodeURIComponent(kw)}` : ""));
      curRows = data.items || [];
      const s = data.summary || {};
      $("#mh-sum").textContent = `共 ${s.total} 台主机 · 在线 ${s.online}(绿) · 离线 ${s.offline}(红)`
        + ` —— TCP 连接可达即在线;点名称可直接修改`;
      const rows = curRows.map(x => `<tr class="${x.online ? "" : "tr-muted"}">
        <td class="mono"><b>${esc(x.ip)}</b></td>
        <td class="num">${x.port}</td>
        <td class="mh-name" style="cursor:pointer" data-id="${x.id}" title="点击编辑名称">${esc(x.name || "＋")}</td>
        <td>${x.online ? '<span class="badge ok">在线</span>'
            : `<span class="badge err">离线${x.offline_hours != null
                ? " " + (x.offline_hours >= 24 ? Math.round(x.offline_hours / 24) + "天" : Math.round(x.offline_hours) + "小时") : ""}</span>`}</td>
        <td style="font-size:12px;color:var(--muted)">${fmtDT(x.last_check_at)}</td>
        <td style="font-size:12px;color:var(--muted)">${fmtDT(x.last_seen_at)}</td>
        <td style="white-space:nowrap">
          <button class="link-btn mh-one" data-id="${x.id}">检测</button>
          <button class="link-btn danger mh-del" data-id="${x.id}" data-ip="${esc(x.ip)}:${x.port}">删除</button>
        </td></tr>`).join("") || `<tr><td colspan="7" style="text-align:center;color:var(--dim);padding:26px">
          暂无主机;点右上「导入 CSV」批量添加,或「＋ 添加主机」逐台录入</td></tr>`;
      $("#mh-list").innerHTML = `<div class="table-wrap"><table class="table">
        <thead><tr><th>IP 地址</th><th style="width:70px">端口</th><th>名称</th><th>状态</th>
        <th>最近检测</th><th>最近在线</th><th style="width:110px">操作</th></tr></thead>
        <tbody>${rows}</tbody></table></div>`;
      $("#mh-pager").innerHTML = `<span>共 ${data.total} 台 · 第 ${data.page}/${data.pages || 1} 页</span>
        <div class="pg-btns">
          <button class="btn btn-ghost btn-sm" id="mh-prev" ${data.page <= 1 ? "disabled" : ""}>上一页</button>
          <button class="btn btn-ghost btn-sm" id="mh-next" ${data.page >= (data.pages || 1) ? "disabled" : ""}>下一页</button>
        </div>`;
      $("#mh-prev").onclick = () => { pageNo--; load(); };
      $("#mh-next").onclick = () => { pageNo++; load(); };
      $$(".mh-del").forEach(b => b.onclick = async () => {
        if (await confirmDialog(`确定删除主机 ${b.dataset.ip}?`, { danger: true })) {
          try { await api(`/api/hosts/${b.dataset.id}`, { method: "DELETE" }); load(); } catch (e) {}
        }
      });
      $$(".mh-one").forEach(b => b.onclick = async () => {
        b.textContent = "检测中";
        try { await api(`/api/hosts/check?ids=${b.dataset.id}`, { method: "POST" }); load(); } catch (e) {}
      });
      $$(".mh-name").forEach(td => td.onclick = async () => {
        const row = curRows.find(x => x.id == td.dataset.id);
        if (!row) return;
        const val = await promptDialog(`主机 ${row.ip}:${row.port} 的名称:`, row.name || "");
        if (val === null || val === row.name) return;
        try {
          await api(`/api/hosts/${row.id}`, { method: "PUT",
            body: { ip: row.ip, port: row.port, name: val, enabled: true } });
          toast("已保存", "success"); load();
        } catch (e) {}
      });
    } catch (e) { $("#mh-list").innerHTML = `<div class="muted-box">加载失败</div>`; }
  };

  const loadCfg = async () => {
    try {
      const c = await api("/api/hosts/config", { silent: true });
      $("#mh-enabled").value = c.enabled ? "1" : "0";
      $("#mh-interval").value = c.interval_min || 5;
      $("#mh-last").textContent = c.last_run ? `上次定时检测:${fmtDT(c.last_run)}` : "未执行过定时检测";
    } catch (e) {}
  };

  $("#mh-save").onclick = async () => {
    const body = { enabled: $("#mh-enabled").value === "1",
                   interval_min: parseInt($("#mh-interval").value, 10) || 5 };
    try {
      await api("/api/hosts/config", { method: "POST", body });
      toast(body.enabled ? `定时检测已启用:每 ${body.interval_min} 分钟一轮` : "定时检测已停用", "success");
      loadCfg();
    } catch (e) {}
  };
  $("#mh-check").onclick = async () => {
    const btn = $("#mh-check");
    btn.disabled = true; btn.textContent = "检测中…";
    try {
      const r = await api("/api/hosts/check", { method: "POST" });
      toast(`检测完成:${r.checked} 台,在线 ${r.online} 台`, "success");
      load(); loadCfg();
    } catch (e) {}
    btn.disabled = false; btn.textContent = "⟳ 立即检测";
  };
  $("#mh-tpl").onclick = async () => {
    try { await downloadFile("/api/hosts/template", "hosts-template.csv"); }
    catch (e) { toast(e.message, "error"); }
  };
  $("#mh-imp-btn").onclick = () => $("#mh-file").click();
  $("#mh-file").onchange = async () => {
    const f = $("#mh-file").files && $("#mh-file").files[0];
    $("#mh-file").value = "";
    if (!f) return;
    try {
      const fd = new FormData();
      fd.append("file", f, f.name);
      const res = await fetch("/api/hosts/import", {
        method: "POST", headers: { Authorization: "Bearer " + store.token }, body: fd });
      const r = await res.json();
      if (!res.ok) { toast(r.detail || "导入失败", "error"); return; }
      const fail = (r.failed || []);
      const m = openModal({ title: "导入结果", wide: true,
        body: `<div id="imp-result"><div class="imp-ok">新增 ${r.added} 台 · 更新 ${r.updated} 台${fail.length ? "" : " · 无失败行"}</div>
          ${fail.length ? `<div class="imp-fail">失败 ${fail.length} 行:<br>${fail.map(x =>
            `第 ${x.line} 行 ${esc(x.ip || "")} — ${esc(x.reason)}`).join("<br>")}</div>` : ""}</div>` });
      const close = h(`<button class="btn btn-primary">关闭</button>`);
      close.onclick = () => { m.close(); };
      m.root.querySelector(".modal-foot").appendChild(close);
      pageNo = 1; load();
    } catch (e) { toast("导入请求失败:" + e.message, "error"); }
  };
  $("#mh-add").onclick = async () => {
    const ip = await promptDialog("主机 IP 地址:");
    if (!ip) return;
    const port = await promptDialog("TCP 端口(1-65535):");
    if (!port) return;
    const name = await promptDialog("名称(可空):") || "";
    try {
      await api("/api/hosts", { method: "POST",
        body: { ip: ip.trim(), port: parseInt(port, 10), name, enabled: true } });
      toast("主机已添加,点「立即检测」探测状态", "success");
      load();
    } catch (e) {}
  };
  $("#mh-clear").onclick = async () => {
    if (await confirmDialog("确定清空全部监控主机?该操作不可恢复。", { danger: true, okText: "清空" })) {
      try { await api("/api/hosts/clear", { method: "POST" }); pageNo = 1; load(); } catch (e) {}
    }
  };
  $("#mh-kw").addEventListener("input", debounce(() => { pageNo = 1; load(); }, 250));
  $("#mh-status").onchange = () => { pageNo = 1; load(); };

  await loadCfg();
  await load();
}

async function viewReports() {
  const page = buildShell("reports");
  page.innerHTML = pageHead("巡检报告", "周期性运维快照:设备变化 / 安全事件 / 网段健康 / 采集状况",
    `<button class="btn btn-primary" id="rp-gen">⟳ 生成本周报告</button>`)
    + `<div class="card" style="margin-bottom:18px;padding:12px 18px">
        <div style="display:flex;gap:12px;flex-wrap:wrap;align-items:flex-end">
          <div class="field" style="min-width:130px"><label>自动生成</label>
            <select class="input" id="rp-enabled">
              <option value="1">启用</option><option value="0">停用</option>
            </select></div>
          <div class="field" style="width:140px"><label>周期（天）</label>
            <input class="input num" id="rp-interval" value="7"></div>
          <div class="field" style="width:140px"><label>保留份数</label>
            <input class="input num" id="rp-keep" value="12"></div>
          <button class="btn btn-primary" id="rp-save">保存设置</button>
          <span class="muted" id="rp-last" style="font-size:12px"></span>
        </div>
      </div>
      <div class="card"><div id="rp-list">加载中…</div>
        <div class="pager" id="rp-pager"></div></div>`;

  let pageNo = 1;

  const loadList = async () => {
    try {
      const data = await api(`/api/reports?page=${pageNo}&size=15`);
      const rows = (data.items || []).map(x => `<tr>
        <td><b>${esc(x.title)}</b>
          ${x.source === "auto" ? '<span class="badge ok">自动</span>' : '<span class="badge neu">手动</span>'}</td>
        <td class="mono" style="font-size:12px">${fmtDT(x.period_start)}<br>~ ${fmtDT(x.period_end)}</td>
        <td style="font-size:12px;color:var(--muted)">${fmtDT(x.created_at)}</td>
        <td style="white-space:nowrap">
          <button class="link-btn rp-view" data-id="${x.id}">查看</button>
          <button class="link-btn rp-html" data-id="${x.id}">导出 HTML</button>
          <button class="link-btn danger rp-del" data-id="${x.id}" data-name="${esc(x.title)}">删除</button>
        </td></tr>`).join("") || `<tr><td colspan="4" style="text-align:center;color:var(--dim);padding:26px">暂无报告;点右上「生成本周报告」立即生成一份</td></tr>`;
      $("#rp-list").innerHTML = `<div class="table-wrap"><table class="table">
        <thead><tr><th>报告</th><th>统计周期</th><th>生成时间</th><th style="width:170px">操作</th></tr></thead>
        <tbody>${rows}</tbody></table></div>`;
      $("#rp-pager").innerHTML = `<span>共 ${data.total} 份 · 第 ${data.page}/${data.pages || 1} 页</span>
        <div class="pg-btns">
          <button class="btn btn-ghost btn-sm" id="rp-prev" ${data.page <= 1 ? "disabled" : ""}>上一页</button>
          <button class="btn btn-ghost btn-sm" id="rp-next" ${data.page >= (data.pages || 1) ? "disabled" : ""}>下一页</button>
        </div>`;
      $("#rp-prev").onclick = () => { pageNo--; loadList(); };
      $("#rp-next").onclick = () => { pageNo++; loadList(); };
      $$(".rp-view").forEach(b => b.onclick = () => openReportModal(parseInt(b.dataset.id, 10)));
      $$(".rp-html").forEach(b => b.onclick = () => downloadReportHtml(parseInt(b.dataset.id, 10)));
      $$(".rp-del").forEach(b => b.onclick = async () => {
        if (await confirmDialog(`确定删除「${b.dataset.name}」?`, { danger: true })) {
          try { await api(`/api/reports/${b.dataset.id}`, { method: "DELETE" }); loadList(); } catch (e) {}
        }
      });
    } catch (e) { $("#rp-list").innerHTML = `<div class="muted-box">加载失败</div>`; }
  };

  const loadCfg = async () => {
    try {
      const c = await api("/api/reports/config", { silent: true });
      $("#rp-enabled").value = c.enabled ? "1" : "0";
      $("#rp-interval").value = c.interval_days || 7;
      $("#rp-keep").value = c.keep || 12;
      $("#rp-last").textContent = c.last_run ? `上次自动生成:${fmtDT(c.last_run)}` : "尚未自动生成过";
    } catch (e) { /* 静默 */ }
  };

  $("#rp-save").onclick = async () => {
    const body = {
      enabled: $("#rp-enabled").value === "1",
      interval_days: parseInt($("#rp-interval").value, 10) || 7,
      keep: parseInt($("#rp-keep").value, 10) || 12,
    };
    try {
      await api("/api/reports/config", { method: "POST", body });
      toast(body.enabled ? `自动巡检已启用:每 ${body.interval_days} 天一份,保留 ${body.keep} 份` : "自动巡检已停用", "success");
      loadCfg();
    } catch (e) { /* toast 已弹 */ }
  };

  $("#rp-gen").onclick = async () => {
    const btn = $("#rp-gen");
    btn.disabled = true; btn.textContent = "生成中…";
    try {
      const r = await api("/api/reports/generate?days=7", { method: "POST" });
      const s = r.summary || {};
      toast(`报告已生成:${s.devices} 台设备 · 新增 ${s.new_devices} · 下线 ${s.gone_devices} · 冲突 ${s.conflicts}`, "success");
      pageNo = 1;
      loadList();
      openReportModal(r.id);
    } catch (e) { /* toast 已弹 */ }
    btn.disabled = false; btn.textContent = "⟳ 生成本周报告";
  };

  await loadCfg();
  await loadList();
}

const downloadReportHtml = async id => {
  try {
    const res = await fetch(`/api/reports/${id}/export`, { headers: { Authorization: "Bearer " + store.token } });
    if (!res.ok) { toast("导出失败", "error"); return; }
    const blob = await res.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "inspect-report-" + id + ".html";
    a.click();
    URL.revokeObjectURL(a.href);
    toast("HTML 已导出,浏览器打开可直接打印为 PDF", "success");
  } catch (e) { toast("导出失败:" + e.message, "error"); }
};

async function openReportModal(id) {
  let data;
  try { data = await api(`/api/reports/${id}`); }
  catch (e) { return; }
  const c = data.content || {};
  const s = c.summary || {};
  const m = openModal({ title: data.title, wide: true,
    body: `<div id="rp-body"></div>`,
    footer: [h(`<button class="btn btn-ghost">关闭</button>`),
             h(`<button class="btn btn-primary">导出 HTML</button>`)] });
  m.root.querySelector(".btn-ghost").onclick = m.close;
  m.root.querySelector(".btn-primary").onclick = () => downloadReportHtml(id);
  const cards = [
    [s.devices, "设备总数", `在线 ${s.online} · 离线 ${s.offline}`],
    [s.rate + "%", "登记率", `已登记 ${s.registered} 台`],
    [s.new_devices, "本期新增", `下线 ${s.gone_devices}`],
    [s.conflicts, "IP 冲突", "当前在线冲突"],
    [s.mac_changes, "改 IP 记录", `待确认 ${s.mac_pending}`],
    [s.port_events, "端口变化", `上下线 ${s.online_events}/${s.offline_events} 次`],
  ];
  const devRows = list => (list || []).map(x => `<tr>
      <td class="mono">${esc(x.ip)}</td>
      <td>${x.online ? '<span class="badge ok">在线</span>' : `<span class="badge err">离线${x.offline_days != null ? " " + Math.round(x.offline_days) + "天" : ""}</span>`}</td>
      <td>${esc(x.vendor || "—")}</td><td>${esc(x.hostname || "")}</td>
      <td style="font-size:12px;color:var(--muted)">${fmtDT(x.last_seen)}</td></tr>`).join("")
    || `<tr><td colspan="5" style="text-align:center;color:var(--dim);padding:18px">无</td></tr>`;
  const mcRows = (c.mac_changes || []).map(x => `<tr>
      <td class="mono">${esc(x.old_ip)} → ${esc(x.new_ip)}</td>
      <td>${fmtMac(x.mac || "")} · ${esc(x.vendor || "")}</td>
      <td>${esc(x.switch_name || "")}</td><td style="font-size:12px">${fmtDT(x.occurred_at)}</td>
      <td>${x.confirmed ? '<span class="badge ok">已确认</span>' : '<span class="badge warn">待确认</span>'}</td></tr>`).join("")
    || `<tr><td colspan="5" style="text-align:center;color:var(--dim);padding:18px">本期无改 IP 记录</td></tr>`;
  const snRows = (c.subnets || []).map(x => `<tr>
      <td>${esc(x.name)}</td><td class="mono" style="font-size:12px">${esc(x.cidr)}</td>
      <td class="num">${x.used}/${x.usable}(${x.occupancy}%)</td>
      <td class="num">${x.devices}</td><td class="num">${x.registered}</td>
      <td class="num">${x.rate}%</td></tr>`).join("");
  const coRows = (c.collects || []).map(x => `<tr>
      <td>${esc(x.switch)}</td><td class="num" style="color:var(--green)">${x.ok}</td>
      <td class="num" style="color:${x.fail ? "var(--red)" : "inherit"}">${x.fail}</td>
      <td style="font-size:12px;color:var(--muted)">${fmtDT(x.last)}</td></tr>`).join("")
    || `<tr><td colspan="4" style="text-align:center;color:var(--dim);padding:18px">本期无采集</td></tr>`;
  $("#rp-body", m.root).innerHTML = `
    <div class="muted" style="font-size:12px;margin-bottom:12px">
      统计周期 ${fmtDT(c.period && c.period.start)} ~ ${fmtDT(c.period && c.period.end)}
      (共 ${(c.period && c.period.days) || 7} 天) · 生成于 ${fmtDT(data.created_at)}</div>
    <div class="stat-grid" style="margin-bottom:16px">${cards.map(c2 => `
      <div class="stat-card"><div class="stat-icon c-cyan">${ICONS.pulse}</div>
      <div><div class="stat-value num">${c2[0]}</div><div class="stat-label">${c2[1]}</div>
      <div class="stat-sub">${c2[2]}</div></div></div>`).join("")}</div>
    <h3 style="font-size:13.5px">本期新增设备(${(c.new_devices || []).length})</h3>
    <div class="table-wrap"><table class="table"><thead><tr><th>IP</th><th>状态</th><th>厂商</th><th>主机名</th><th>最近在线</th></tr></thead><tbody>${devRows(c.new_devices)}</tbody></table></div>
    <h3 style="font-size:13.5px">本期下线设备(${(c.gone_devices || []).length})</h3>
    <div class="table-wrap"><table class="table"><thead><tr><th>IP</th><th>状态</th><th>厂商</th><th>主机名</th><th>最近在线</th></tr></thead><tbody>${devRows(c.gone_devices)}</tbody></table></div>
    <h3 style="font-size:13.5px">离线超期 ≥${s.overdue_days || 30} 天(${(c.overdue || []).length})</h3>
    <div class="table-wrap"><table class="table"><thead><tr><th>IP</th><th>状态</th><th>厂商</th><th>主机名</th><th>最近在线</th></tr></thead><tbody>${devRows(c.overdue)}</tbody></table></div>
    <h3 style="font-size:13.5px">改 IP 记录(${(c.mac_changes || []).length})</h3>
    <div class="table-wrap"><table class="table"><thead><tr><th>变化</th><th>MAC · 厂商</th><th>交换机</th><th>时间</th><th>确认</th></tr></thead><tbody>${mcRows}</tbody></table></div>
    <h3 style="font-size:13.5px">各网段健康</h3>
    <div class="table-wrap"><table class="table"><thead><tr><th>子网</th><th>网段</th><th>占用</th><th>ARP 设备</th><th>已登记</th><th>登记率</th></tr></thead><tbody>${snRows}</tbody></table></div>
    <h3 style="font-size:13.5px">采集状况(成功 ${s.collect_ok || 0} / 失败 ${s.collect_fail || 0})</h3>
    <div class="table-wrap"><table class="table"><thead><tr><th>交换机</th><th>成功</th><th>失败</th><th>最近采集</th></tr></thead><tbody>${coRows}</tbody></table></div>`;
}

async function viewSubnetGrid(subnetId) {
  const page = buildShell("subnets");
  page.innerHTML = pageHead("子网网格", "加载中…");
  let g;
  try { g = await api(`/api/subnets/${subnetId}/grid`); }
  catch (e) { return; }
  _gridPage = { subnetId, reload: () => viewSubnetGrid(subnetId) };
  const s = g.subnet;
  const t = g.totals || {};
  const occ = t.usable ? Math.round((t.used / t.usable) * 1000) / 10 : 0;

  const cellMap = {};

  /* 交换机 / VLAN 固定切换控件：选项来自全系统 ARP 数据（flows）。
     纯导航：选中后跳转到对应子网，落地始终是 全部交换机/全部 VLAN 的完整网格 */
  const flows = (g.nav && g.nav.flows) || [];
  const hereCount = pred => flows
    .filter(f => f.subnet === subnetId && pred(f))
    .reduce((s, f) => s + f.count, 0);
  const swNames = Array.from(new Set(flows.map(f => f.switch)))
    .sort((a, b) => a.localeCompare(b, "zh-Hans-CN"));
  const vlanList = Array.from(new Set(flows.map(f => f.vlan)))
    .sort((a, b) => ((a === "" ? 1e9 : parseInt(a, 10) || 0)
      - (b === "" ? 1e9 : parseInt(b, 10) || 0)) || a.localeCompare(b));

  /* 格子是否匹配搜索关键字（仅搜索框过滤使用；网格格式固定为全量视图） */
  const matchCell = (c, kw) => {
    if (kw && c.ip.indexOf(kw) === -1) return false;
    return true;
  };

  const blocksHtml = g.blocks.map(b => `
    <div class="card block-panel" data-net="${esc(b.network)}">
      <div class="block-head">
        <span class="block-net mono">${esc(b.network)}</span>
        <span class="block-stat">已用 ${b.used} / ${b.usable} · ${b.usable ? Math.round(b.used / b.usable * 100) : 0}%</span>
      </div>
      <div class="ip-grid">
        ${b.cells.map(c => {
          cellMap[c.ip] = c;
          return `<div class="cell s-${c.status} ${c.is_gateway ? "is-gateway" : ""} ${c.conflict ? "conflict" : ""}" data-ip="${c.ip}" title="">${c.label}</div>`;
        }).join("")}
      </div>
    </div>`).join("");

  page.innerHTML = `
    ${pageHead(
      `<a href="#/app/subnets" style="color:var(--muted);font-size:14px;font-weight:400;margin-right:8px">← 返回</a>${esc(s.name)} <span class="mono" style="font-size:14px;color:var(--muted);font-weight:400">${esc(s.cidr)}</span>`,
      `${s.gateway ? "网关 " + esc(s.gateway) + " · " : ""}${s.description ? esc(s.description) + " · " : ""}已用 <b class="num">${t.used || 0}</b> / 可用 <b class="num">${t.usable || 0}</b>（${occ}%）`,
      `<input class="input" id="grid-search" placeholder="搜索 IP，如 .100">
       ${canOperate() ? '<button class="btn btn-ghost" id="grid-bulk">批量操作</button>' : ""}
       <button class="btn btn-ghost" id="grid-refresh">⟳ 刷新</button>`
    )}
    <div class="card grid-toolbar" style="margin-bottom:18px;padding:12px 18px">
      <div class="legend">
        <span class="lg"><i class="sw sw-free"></i>空闲 <b class="lg-cnt" data-k="free">0</b></span>
        <span class="lg"><i class="sw sw-inuse"></i>在线占用（ARP） <b class="lg-cnt" data-k="in_use">0</b></span>
        <span class="lg"><i class="sw sw-conflict"></i>IP 冲突 <b class="lg-cnt" data-k="conflict">0</b></span>
        <span class="lg"><i class="sw sw-registered"></i>已登记 <b class="lg-cnt" data-k="registered">0</b></span>
        <span class="lg"><i class="sw sw-reserved"></i>已保留 <b class="lg-cnt" data-k="reserved">0</b></span>
        <span class="lg"><i class="sw sw-offline"></i>离线（曾在线） <b class="lg-cnt" data-k="offline">0</b></span>
        <span class="lg"><i class="sw sw-special"></i>网络/广播地址 <b class="lg-cnt" data-k="special">0</b></span>
        <span class="lg"><i class="sw sw-gateway"></i>网关 <b class="lg-cnt" data-k="gateway">0</b></span>
      </div>
      ${flows.length ? `
      <div class="toolbar-filters">
        <select class="input" id="grid-switch" title="切换 / 筛选来源交换机">
          <option value="">全部交换机</option>
          ${swNames.map(n => {
            const here = hereCount(f => f.switch === n);
            return `<option value="${esc(n)}">${esc(n)}${here ? ` · 本网段 ${here}` : ""}</option>`;
          }).join("")}
        </select>
        <select class="input" id="grid-vlan" title="切换 / 筛选 VLAN">
          <option value="">全部 VLAN</option>
          ${vlanList.map(v => {
            const here = hereCount(f => f.vlan === v);
            return `<option value="${v === "" ? VLAN_NONE : esc(v)}">${v === "" ? "未识别 VLAN" : "VLAN " + esc(v)}${here ? ` · 本网段 ${here}` : ""}</option>`;
          }).join("")}
        </select>
      </div>` : ""}
      <div class="toolbar-right">
        <span id="filter-hint" style="font-size:12px;color:var(--dim)">悬停查看详情 · 点击登记/保留</span>
      </div>
    </div>
    <div id="grid-blocks"></div>`;
  $("#grid-blocks").innerHTML = blocksHtml;
  _gridPage.cellMap = cellMap;
  _gridPage.fields = g.fields || [];

  /* Tooltip（事件委托） */
  const gridRoot = $("#grid-blocks");
  gridRoot.addEventListener("mousemove", e => {
    const cell = e.target.closest(".cell");
    if (!cell) { hideTooltip(); return; }
    const c = cellMap[cell.dataset.ip];
    if (!c) { hideTooltip(); return; }
    showTooltip(e.clientX, e.clientY, buildCellTip(c));
  });
  gridRoot.addEventListener("mouseleave", hideTooltip);
  gridRoot.addEventListener("click", e => {
    const cell = e.target.closest(".cell");
    if (!cell) return;
    const c = cellMap[cell.dataset.ip];
    if (!c || c.status === "special") return;
    openIpModal(c);
  });

  /* 图例数量随当前可见格子实时更新（网关/冲突为附加标记，单独计数） */
  const updateLegend = cells => {
    const cnt = { free: 0, in_use: 0, offline: 0, registered: 0, reserved: 0, special: 0, gateway: 0, conflict: 0 };
    cells.forEach(c => {
      if (c.status in cnt) cnt[c.status] += 1;
      if (c.is_gateway) cnt.gateway += 1;
      if (c.conflict) cnt.conflict += 1;
    });
    $$(".lg-cnt").forEach(b => { b.textContent = cnt[b.dataset.k] || 0; });
  };
  updateLegend(Object.values(cellMap));

  /* 搜索框过滤：不匹配的格子淡出（唯一的临时过滤，页面默认格式固定为全量视图）。
     同步执行，不做防抖——过滤上千格子仅 1~2ms，而浏览器对后台/隐藏页面的
     setTimeout 有节流，防抖会导致切走面板后过滤/恢复迟迟不生效 */
  const runFilters = () => {
    const kw = ($("#grid-search").value || "").trim();
    const visible = [];
    $$(".cell", gridRoot).forEach(el => {
      const ok = matchCell({ ip: el.dataset.ip }, kw);
      el.classList.toggle("hidden-cell", !ok);
      if (ok) visible.push(cellMap[el.dataset.ip] || {});
    });
    updateLegend(visible);
    const hint = $("#filter-hint");
    if (hint) hint.textContent = kw
      ? `筛选匹配 ${visible.length} 个 IP（清空恢复全部）`
      : "悬停查看详情 · 点击登记/保留";
  };
  /* 交换机 / VLAN 下拉：纯导航。跳转到匹配地址数最多的子网并显示其完整网格；
     目标就是当前子网时，恢复“全部”并提示本网段命中数，网格保持全量不动。
     切换交换机时清空 VLAN 选择（VLAN 归属交换机，避免无效组合） */
  const onNavChange = (who) => {
    const swEl = $("#grid-switch"), vlanEl = $("#grid-vlan");
    if (who === "switch" && vlanEl && vlanEl.value) vlanEl.value = "";
    const sw = swEl ? swEl.value : "";
    const vlanSel = vlanEl ? vlanEl.value : "";
    const hasVlan = vlanSel !== "";
    const vlanKey = vlanSel === VLAN_NONE ? "" : vlanSel;
    const setHint = msg => {
      const hint = $("#filter-hint");
      if (hint) hint.textContent = msg;
    };
    if (!sw && !hasVlan) { setHint("悬停查看详情 · 点击登记/保留"); return; }
    const cand = flows.filter(f =>
      (!sw || f.switch === sw) && (!hasVlan || f.vlan === vlanKey));
    if (!cand.length) {
      if (swEl) swEl.value = "";
      if (vlanEl) vlanEl.value = "";
      setHint("该条件下暂无采集数据"); return;
    }
    const best = cand.reduce((a, b) => (b.count > a.count ? b : a));
    if (best.subnet === subnetId) {
      /* 命中数据就在当前子网：网格已是答案，恢复“全部”保持固定格式 */
      const here = hereCount(f => (!sw || f.switch === sw) && (!hasVlan || f.vlan === vlanKey));
      if (swEl) swEl.value = "";
      if (vlanEl) vlanEl.value = "";
      setHint(`该选择的数据就在本网段（${here} 个地址），已显示全部`);
      return;
    }
    location.hash = `#/app/subnet/${best.subnet}`; /* 落地为完整网格视图 */
  };
  $("#grid-search").addEventListener("input", runFilters);
  if ($("#grid-vlan")) $("#grid-vlan").addEventListener("change", () => onNavChange("vlan"));
  if ($("#grid-switch")) $("#grid-switch").addEventListener("change", () => onNavChange("switch"));

  /* 全局搜索跳转过来：滚动到目标 IP 格子并高亮 */
  if (_pendingHighlight) {
    const ip = _pendingHighlight;
    _pendingHighlight = null;
    const el = gridRoot.querySelector(`.cell[data-ip="${ip}"]`);
    if (el) {
      el.scrollIntoView({ block: "center" });
      el.classList.add("hl");
      const search = $("#grid-search");
      if (search) { search.value = ip; search.dispatchEvent(new Event("input")); }
      setTimeout(() => el.classList.remove("hl"), 4000);
    }
  }
  $("#grid-refresh").onclick = () => viewSubnetGrid(subnetId);
  if ($("#grid-bulk")) $("#grid-bulk").onclick = () => openBulkModal(subnetId, () => viewSubnetGrid(subnetId));
}

function openBulkModal(subnetId, reload) {
  const fdefs = (_gridPage && _gridPage.fields) || [];
  const fieldHtml = fdefs.map(f =>
    `<div class="field"><label>${esc(f.label)}</label>
      <input class="input" id="bulk-field-${esc(f.key)}" maxlength="255"></div>`).join("");
  const body = `
    <div class="field"><label>操作</label>
      <select class="input" id="bulk-action">
        <option value="register">登记（已登记）</option>
        <option value="reserve">保留（已保留）</option>
        <option value="free">释放（删除登记信息）</option>
      </select></div>
    <div class="field"><label>IP 列表（每行一个，也支持逗号 / 空格分隔）</label>
      <textarea class="input" id="bulk-ips" style="width:100%;height:140px;resize:vertical;font-family:Consolas,monospace"
        placeholder="192.168.1.20&#10;192.168.1.21, 192.168.1.22"></textarea></div>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px">
      <div class="field"><label>主机名（可选）</label><input class="input" id="bulk-hostname" maxlength="128"></div>
      <div class="field"><label>描述（可选）</label><input class="input" id="bulk-desc" maxlength="255"></div>
    </div>
    ${fieldHtml}
    <div class="muted" style="font-size:12px;margin:4px 0 8px">
      留空的主机名 / 字段不会覆盖已有值；释放只删除登记信息，不清除 ARP 历史。
    </div>
    <div id="bulk-result"></div>`;
  const cancel = h(`<button class="btn btn-ghost">取消</button>`);
  const run = h(`<button class="btn btn-primary">执行批量操作</button>`);
  const m = openModal({ title: "批量操作 IP", wide: true, body, footer: [cancel, run] });
  cancel.onclick = m.close;
  run.onclick = async () => {
    const ips = ($("#bulk-ips").value || "").split(/[\s,;]+/).map(x => x.trim()).filter(Boolean);
    if (!ips.length) { toast("请填写至少一个 IP", "error"); return; }
    const fields = {};
    fdefs.forEach(f => {
      const v = ($(`#bulk-field-${f.key}`).value || "").trim();
      if (v) fields[f.key] = v;
    });
    const btn = run;
    btn.disabled = true; btn.textContent = "执行中…";
    try {
      const r = await api(`/api/subnets/${subnetId}/ips/bulk`, {
        method: "POST", body: {
          action: $("#bulk-action").value,
          ips,
          hostname: $("#bulk-hostname").value.trim() || null,
          description: $("#bulk-desc").value.trim() || null,
          fields,
        },
      });
      $("#bulk-result").innerHTML = `<div class="muted-box">
        已处理 <b class="num">${r.ok}</b> 个地址，失败 ${(r.failed || []).length} 个。
        ${(r.failed || []).length ? `<div class="imp-fail" style="margin-top:8px">${r.failed.map(x =>
          `${esc(x.ip)}：${esc(x.reason)}`).join("<br>")}</div>` : ""}
      </div>`;
      if (r.ok) { reload && reload(); }
    } catch (e) { /* toast 已弹 */ }
    btn.disabled = false; btn.textContent = "执行批量操作";
  };
}

function buildCellTip(c) {
  const color = STATUS_TT_COLOR[c.status] || "#93a5c4";
  let html = `<div class="tt-ip"><span class="mono">${esc(c.ip)}</span>
    <span class="tt-status" style="color:${color};border-color:${color}55;background:${color}18">${STATUS_TEXT[c.status] || c.status}${c.is_gateway ? " · 网关" : ""}</span></div>`;
  if (c.conflict) {
    const cl = (c.arp || []).filter(a => a.online);
    html += `<div class="tt-conflict">⚠ IP 冲突：多个设备同时使用该地址<br>${cl.map(a =>
      `<span class="mono">${fmtMac(a.mac)}</span>（${esc(a.vendor || "未知厂商")} · ${esc(a.switch_name)}）`).join("<br>")}</div>`;
  }
  const arp = (c.arp && c.arp[0]) || null;
  if (arp) {
    html += `<div class="tt-sec"><div class="tt-sec-label">ARP 数据（${c.arp.length > 1 ? c.arp.length + " 处来源，显示最新" : "最新采集"}）</div>
      <div class="tt-row"><span>状态</span><b style="color:${arp.online ? "#16a34a" : "#ef4444"}">${arp.online ? "在线" : "离线"}</b></div>
      <div class="tt-row"><span>MAC</span><b class="mono">${fmtMac(arp.mac)}</b></div>
      <div class="tt-row"><span>厂商</span><b>${esc(arp.vendor || "—")}</b></div>
      <div class="tt-row"><span>VLAN</span><b>${esc(arp.vlan || "—")}</b></div>
      <div class="tt-row"><span>接口</span><b>${esc(arp.interface || "—")}</b></div>
      <div class="tt-row"><span>来源</span><b>${esc(arp.switch_name || "—")}</b></div>
    ${arp.online
      ? `<div class="tt-row"><span>首次发现</span><b>${fmtDT(arp.collected_at)}</b></div>
         <div class="tt-row"><span>最近采集</span><b>${fmtDT(arp.last_seen_at)}</b></div>`
      : `<div class="tt-row"><span>首次发现</span><b>${fmtDT(arp.collected_at)}</b></div>
         <div class="tt-row"><span>最近在线</span><b>${fmtDT(arp.last_seen_at)}</b></div>`}</div>`;
  }
  if (c.record) {
    html += `<div class="tt-sec"><div class="tt-sec-label">登记信息</div>
      <div class="tt-row"><span>主机名</span><b>${esc(c.record.hostname || "—")}</b></div>
      <div class="tt-row"><span>描述</span><b>${esc(c.record.description || "—")}</b></div>`;
    const fdefs = (_gridPage && _gridPage.fields) || [];
    const fv = c.record.fields || {};
    fdefs.forEach(f => {
      if (fv[f.key]) html += `<div class="tt-row"><span>${esc(f.label)}</span><b>${esc(fv[f.key])}</b></div>`;
    });
    html += `</div>`;
  }
  return html;
}

/* 离线地址清除的二次确认区：列出将被删除的内容 */
function clearConfirmHtml(c) {
  const rec = c.record;
  const fdefs = (_gridPage && _gridPage.fields) || [];
  const fv = (rec && rec.fields) || {};
  const items = [`离线记录 ${c.arp.length} 条（${c.arp.map(a => fmtMac(a.mac)).join("、")}）`];
  if (rec) {
    const parts = [];
    if (rec.hostname) parts.push(`主机名 ${rec.hostname}`);
    if (rec.description) parts.push(`描述 ${rec.description}`);
    fdefs.forEach(f => { if (fv[f.key]) parts.push(`${f.label} ${fv[f.key]}`); });
    items.push(parts.length ? "登记信息：" + parts.join("，") : "登记信息");
  }
  items.push("上下线历史记录");
  return `<div class="conflict-box" id="ip-clear-box" style="display:none">
    <b>确认清除 ${esc(c.ip)}？</b>以下内容将被永久删除，该地址恢复为空闲：
    <div style="margin-top:6px">${items.map(t => `· ${esc(t)}<br>`).join("")}</div>
    <div style="display:flex;gap:8px;margin-top:10px">
      <button class="btn btn-danger" id="ip-clear-ok">确认清除</button>
      <button class="btn btn-ghost" id="ip-clear-no">取消</button>
    </div>
  </div>`;
}

function openIpModal(c) {
  const arp = (c.arp && c.arp[0]) || null;
  const fdefs = (_gridPage && _gridPage.fields) || [];
  const fv = (c.record && c.record.fields) || {};
  const cancel = h(`<button class="btn btn-ghost">取消</button>`);
  const ok = h(`<button class="btn btn-primary">保存</button>`);
  /* 离线地址可一键清除（arp 列表按在线优先排序，首条离线即全部离线） */
  const clearable = !!arp && !arp.online;
  const m = openModal({
    title: `IP 详情 · ${c.ip}`,
    wide: fdefs.length > 2,
    body: `
      ${c.conflict ? `<div class="conflict-box"><b>⚠ IP 地址冲突</b>：以下设备正同时使用该地址，请尽快处理
        ${(c.arp || []).filter(a => a.online).map(a => `
          <div class="conflict-mac"><span class="mono">${fmtMac(a.mac)}</span>
            <span>${esc(a.vendor || "未知厂商")}</span><span>${esc(a.switch_name)} · ${esc(a.interface || "—")}</span></div>`).join("")}
        </div>` : ""}
      ${arp
        ? `<div class="arp-box">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:12px">
              <div class="tt-sec-label">ARP 实时数据</div>
              ${clearable ? `<button class="btn btn-danger btn-sm" id="ip-clear-btn" title="删除该地址的离线记录、登记信息与上下线历史，恢复为空闲">清除此地址</button>` : ""}
            </div>
            <div class="arp-row"><span>状态</span><b style="color:${arp.online ? "#16a34a" : "#ef4444"}">${arp.online ? "在线" : "离线（最近在线 " + fmtDT(arp.last_seen_at) + "）"}</b></div>
            <div class="arp-row"><span>MAC</span><b class="mono">${fmtMac(arp.mac)}</b></div>
            <div class="arp-row"><span>厂商</span><b>${esc(arp.vendor || "—")}</b></div>
            <div class="arp-row"><span>VLAN</span><b>${esc(arp.vlan || "—")}</b></div>
            <div class="arp-row"><span>接口</span><b>${esc(arp.interface || "—")}</b></div>
            <div class="arp-row"><span>来源交换机</span><b>${esc(arp.switch_name || "—")}</b></div>
            <div class="arp-row"><span>首次发现</span><b>${fmtDT(arp.collected_at)}</b></div>
            <div class="arp-row"><span>${arp.online ? "最近采集" : "最近在线"}</span><b>${fmtDT(arp.last_seen_at)}</b></div></div>`
        : `<div class="arp-box muted-box">ARP 表中暂无记录（当前未在线）</div>`}
      ${clearable ? clearConfirmHtml(c) : ""}
      <div class="tl-head">设备时间线 · 上线 / 离线 / MAC 变更</div>
      <div id="ip-timeline" class="timeline"><span class="tl-empty">加载中…</span></div>
      <div class="field"><label>登记状态</label>
        <select class="input" id="ip-status">
          <option value="registered">已登记（记录用途信息）</option>
          <option value="reserved">已保留（预留/禁用）</option>
          <option value="free">释放（清除登记信息）</option>
        </select></div>
      <div class="field"><label>主机名</label><input class="input" id="ip-hostname" value="${esc(c.record ? c.record.hostname || "" : "")}" placeholder="如 web-server-01"></div>
      <div class="field"><label>描述</label><input class="input" id="ip-desc" value="${esc(c.record ? c.record.description || "" : "")}" placeholder="用途、负责人等"></div>
      ${fdefs.map(f => `<div class="field"><label>${esc(f.label)}</label>
        <input class="input ip-extra" data-key="${esc(f.key)}" value="${esc(fv[f.key] || "")}" placeholder="${esc(f.label)}"></div>`).join("")}`,
    footer: [cancel, ok],
  });
  $("#ip-status", m.body).value = c.record ? c.record.status : "registered";
  loadTimeline($("#ip-timeline", m.body), c.ip);
  cancel.onclick = closeModal;
  const clearBtn = $("#ip-clear-btn", m.body);
  if (clearBtn) {
    /* 确认区内联在 ARP 框正下方（打开弹窗即可见）：模态框是单槽，
       用 confirmDialog 会把 IP 弹窗顶掉 */
    const box = $("#ip-clear-box", m.body);
    clearBtn.onclick = () => { box.style.display = box.style.display === "none" ? "" : "none"; };
    $("#ip-clear-no", m.body).onclick = () => { box.style.display = "none"; };
    $("#ip-clear-ok", m.body).onclick = async e => {
      const btn = e.currentTarget;
      btn.disabled = true; btn.textContent = "清除中…";
      try {
        await api(`/api/subnets/${_gridPage.subnetId}/ips/${c.ip}`, { method: "DELETE" });
        toast(`已清除 ${c.ip}，该地址恢复为空闲`, "success");
        closeModal();
        _gridPage.reload();
      } catch (err) { /* toast 已弹 */
        btn.disabled = false; btn.textContent = "确认清除";
      }
    };
  }
  ok.onclick = async () => {
    const fields = {};
    $$(".ip-extra", m.body).forEach(el => { fields[el.dataset.key] = el.value.trim(); });
    const body = {
      status: $("#ip-status", m.body).value,
      hostname: $("#ip-hostname", m.body).value.trim() || null,
      description: $("#ip-desc", m.body).value.trim() || null,
      fields,
    };
    try {
      await api(`/api/subnets/${_gridPage.subnetId}/ips/${c.ip}`, { method: "PATCH", body });
      toast("已保存", "success");
      closeModal();
      _gridPage.reload();
    } catch (e) { /* toast 已弹 */ }
  };
}

/* 设备时间线：上线 / 离线 / MAC 变更历史（新事件在前） */
async function loadTimeline(container, ip) {
  if (!container) return;
  try {
    const r = await api(`/api/timeline?ip=${encodeURIComponent(ip)}&limit=30`);
    const items = r.items || [];
    if (!items.length) {
      container.innerHTML = `<span class="tl-empty">暂无历史事件（采集发现状态变化后开始记录）</span>`;
      return;
    }
    const ICON = { online: "↑", offline: "↓", mac_change: "⇄" };
    container.innerHTML = items.map(e => `
      <div class="tl-item tl-${e.event}">
        <span class="tl-time mono">${fmtDT(e.occurred_at)}</span>
        <span class="tl-ev">${ICON[e.event] || "•"} ${esc(e.event_cn)}</span>
        <span class="tl-mac mono">${e.event === "mac_change" && e.old_mac ? fmtMac(e.old_mac) + " → " : ""}${fmtMac(e.mac || "")}</span>
        ${e.vendor ? `<span class="tl-vendor">${e.event === "mac_change" && e.old_vendor && e.old_vendor !== e.vendor ? esc(e.old_vendor) + " → " + esc(e.vendor) : esc(e.vendor)}</span>` : ""}
        ${e.switch_name ? `<span class="tl-sw">${esc(e.switch_name)}</span>` : ""}
      </div>`).join("");
  } catch (e) {
    container.innerHTML = `<span class="tl-empty">时间线加载失败</span>`;
  }
}

/* ============================================================
 * 视图：交换机管理
 * ============================================================ */
const VENDOR_TEXT = { huawei: "华为", h3c: "H3C", cisco: "思科" };

async function viewSwitches() {
  const page = buildShell("switches");
  page.innerHTML = pageHead("交换机管理", "通过 SSH 采集 ARP 表、MAC 地址表、LLDP 邻居与端口状态",
    `<button class="btn btn-ghost" id="btn-collect-all">⟳ 全部采集</button>
     <button class="btn btn-primary" id="btn-add-sw">＋ 添加交换机</button>`)
    + `<div class="card"></div>`;
  let _swList = [];
  $("#btn-add-sw").onclick = () => openSwitchModal(null, loadList);
  $("#btn-collect-all").onclick = async () => {
    const btn = $("#btn-collect-all");
    btn.disabled = true; btn.textContent = "批量采集中…";
    let createdTotal = 0;
    for (const sw of _swList) {
      if (!sw.enabled) continue;
      try {
        const r = await api(`/api/switches/${sw.id}/collect`, { method: "POST", silent: true });
        if (r && r.created_subnets) createdTotal += r.created_subnets;
      } catch (e) { /* 单台失败继续 */ }
    }
    btn.disabled = false; btn.textContent = "⟳ 全部采集";
    toast("批量采集完成" + (createdTotal ? `，已自动创建 ${createdTotal} 个子网` : ""), "success");
    loadList();
  };
  await loadList();

  async function loadList() {
    let list;
    try { list = (await api("/api/switches")).items || []; }
    catch (e) { return; }
    _swList = list;
    const rows = list.map(x => `
      <tr>
        <td><b>${esc(x.name)}</b>${x.note ? `<div style="font-size:11.5px;color:var(--dim)">${esc(x.note)}</div>` : ""}</td>
        <td class="mono">${esc(x.ip)}:${x.port}</td>
        <td><span class="badge neu">${VENDOR_TEXT[x.vendor] || esc(x.vendor)}</span></td>
        <td>${esc(x.username || "—")}</td>
        <td><span class="badge ${x.enabled ? "info" : "neu"}">${x.enabled ? "启用" : "停用"}</span></td>
        <td>${x.last_collect_at ? `<span class="badge ${x.last_ok ? "ok" : "err"}">${x.last_ok ? "成功" : "失败"}</span> <span class="mono" style="font-size:11.5px;color:var(--dim)">${fmtDT(x.last_collect_at)}</span>` : '<span style="color:var(--dim)">从未采集</span>'}</td>
        <td class="num" title="在线 / 总数（含离线历史）">${x.arp_online}/${x.arp_count}</td>
        <td style="white-space:nowrap">
          <button class="link-btn act-collect" data-id="${x.id}" data-name="${esc(x.name)}">采集</button>
          <button class="link-btn act-ports" data-id="${x.id}" data-name="${esc(x.name)}">端口</button>
          <button class="link-btn act-arp" data-id="${x.id}" data-name="${esc(x.name)}">ARP 表</button>
          <button class="link-btn act-logs" data-id="${x.id}" data-name="${esc(x.name)}">日志</button>
          <button class="link-btn act-edit" data-id="${x.id}">编辑</button>
          <button class="link-btn danger act-del" data-id="${x.id}" data-name="${esc(x.name)}">删除</button>
        </td>
      </tr>`).join("") || `<tr><td colspan="8">
        <div class="empty"><div class="empty-icon">▦</div><p>还没有交换机，点击「添加交换机」接入网内设备<br>支持华为 / H3C / 思科，需开启 SSH 管理账号</p>
        <button class="btn btn-primary" onclick="document.getElementById('btn-add-sw').click()">＋ 添加交换机</button></div></td></tr>`;

    page.querySelector(".card").innerHTML = `<div id="topo-hint"></div><div class="table-wrap"><table class="table">
      <thead><tr><th>名称</th><th>管理地址</th><th>厂商</th><th>SSH 用户</th><th>状态</th><th>最近采集</th><th>ARP 条目</th><th style="width:230px">操作</th></tr></thead>
      <tbody>${rows}</tbody></table></div>`;
    /* LLDP 发现了还没纳入管理的交换机 → 提示去拓扑页查看 */
    api("/api/topology", { silent: true }).then(t => {
      const n = ((t.counts || {}).unmanaged_switches) || 0, hint = $("#topo-hint");
      if (n && hint) hint.innerHTML = `<a href="#/app/topology">LLDP 发现 <b>${n}</b> 台尚未纳管的交换机 / 路由器 · 查看网络拓扑 →</a>`;
    }).catch(() => { /* 拓扑接口不可用时不必提示 */ });

    $$(".act-collect", page).forEach(b => b.onclick = async () => {
      b.disabled = true; b.textContent = "采集中…";
      try {
        const r = await api(`/api/switches/${b.dataset.id}/collect`, { method: "POST" });
        toast(`「${b.dataset.name}」采集成功：${r.count} 条 ARP（${r.duration_ms}ms）`
          + (r.created_subnets ? `，已自动创建 ${r.created_subnets} 个子网` : ""), "success");
      } catch (e) { /* toast 已弹 */ }
      loadList();
    });
    $$(".act-arp", page).forEach(b => b.onclick = () => openArpModal({ id: b.dataset.id, name: b.dataset.name }));
    $$(".act-ports", page).forEach(b => b.onclick = () => openPortsModal({ id: b.dataset.id, name: b.dataset.name }));
    $$(".act-logs", page).forEach(b => b.onclick = () => openLogsModal({ id: b.dataset.id, name: b.dataset.name }));
    $$(".act-edit", page).forEach(b => b.onclick = () => {
      openSwitchModal(list.find(x => x.id == b.dataset.id), loadList);
    });
    $$(".act-del", page).forEach(b => b.onclick = async () => {
      if (await confirmDialog(`确定删除交换机「${b.dataset.name}」？其 ARP 数据与日志将一并删除。`)) {
        await api(`/api/switches/${b.dataset.id}`, { method: "DELETE" });
        toast("交换机已删除", "success");
        loadList();
      }
    });
  }
}

/* ============================================================
 * 视图：网络拓扑
 * 根据 LLDP 邻居还原「已纳管交换机 / 未纳管邻居」及其连线。邻居的管理地址、
 * 下挂终端由后端用 ARP 表、MAC 地址表关联好(/api/topology),这里只负责画图。
 * 手写 SVG:分层布局 + 拖动平移 + 滚轮缩放 + 节点可拖动,无外部图形库。
 * ============================================================ */
const TOPO_KIND = {
  managed: { text: "已纳管交换机", cls: "ok" },
  switch: { text: "交换机 / 路由器", short: "交换机", cls: "violet" },
  ap: { text: "无线 AP", short: "AP", cls: "warn" },
  endpoint: { text: "终端", short: "终端", cls: "neu" },
  unknown: { text: "未知", short: "未知", cls: "neu" },
};
const TOPO_KIND_SRC = {
  caps: "按 LLDP 能力集判断", portid: "按对端端口形态推断", macs: "按端口下的 MAC 数量推测",
};
const TOPO_MGMT = {
  lldp: { text: "LLDP", cls: "ok", tip: "邻居通过 LLDP 报出的管理地址" },
  arp: { text: "ARP", cls: "info", tip: "LLDP 未报管理地址；用 Chassis MAC 在 ARP 表里匹配到" },
  inferred: { text: "推断", cls: "warn", tip: "与 Chassis MAC 同前缀、只差几位且就学在该端口上的 MAC 所对应的 ARP 地址" },
};
const TG_NW = 178, TG_NH = 66;   /* 拓扑节点卡片尺寸(SVG 坐标) */

/* 按显示宽度截断:中文按 2 个字符宽度计 */
function tgClip(s, max) {
  s = String(s == null ? "" : s);
  let used = 0, out = "";
  for (const ch of s) {
    used += ch.charCodeAt(0) > 255 ? 2 : 1;
    if (used > max) return out.slice(0, -1) + "…";
    out += ch;
  }
  return out;
}

/* 拓扑页 / 端口视图里的 IP → 所属子网网格并高亮 */
async function jumpToIp(ip) {
  try {
    const s = await api("/api/search?q=" + encodeURIComponent(ip));
    const hit = (s.items || []).find(i => i.ip === ip);
    if (hit && hit.subnet) {
      _pendingHighlight = ip;
      closeModal();
      location.hash = "#/app/subnet/" + hit.subnet.id;
    } else toast("该 IP 不在任何已登记子网内", "error");
  } catch (e) { /* toast 已弹 */ }
}

async function viewTopology() {
  let showEndpoints = localStorage.getItem("ipam_topo_ep") !== "0";   /* 是否在图上显示终端 */
  const page = buildShell("topology");
  page.innerHTML = pageHead("网络拓扑",
      "根据 LLDP 邻居还原交换机之间的连线；邻居的管理地址、下挂终端由 ARP 表与 MAC 地址表自动关联",
      `<button class="btn btn-ghost" id="topo-refresh">⟳ 刷新</button>`)
    + `<div class="topo-summary" id="topo-kpis"></div>
       <div class="card">
        <div class="topo-bar">
          <div class="legend">
            <span><i class="tg-key managed"></i>已纳管交换机</span>
            <span><i class="tg-key unmanaged"></i>未纳管交换机</span>
            <span><i class="tg-key endpoint"></i>终端 / AP</span>
            <span><i class="tg-line both"></i>两端互见</span>
            <span><i class="tg-line one"></i>仅单侧上报</span>
          </div>
          <div class="topo-ctl">
            <label class="topo-check" title="终端(PC、摄像头等)较多时可以先隐藏,只看交换机之间的连线"><input type="checkbox" id="topo-endpoints"${showEndpoints ? " checked" : ""}>显示终端</label>
            <button class="btn btn-sm btn-ghost" id="topo-fit" title="缩放到全部节点可见">⤢ 适应窗口</button>
            <button class="btn btn-sm btn-ghost" id="topo-zoom-out" title="缩小">－</button>
            <span class="mono topo-zoom" id="topo-zoom">100%</span>
            <button class="btn btn-sm btn-ghost" id="topo-zoom-in" title="放大">＋</button>
          </div>
        </div>
        <div class="topo-wrap" id="topo-wrap">
          <svg id="topo-svg" xmlns="http://www.w3.org/2000/svg"><g id="topo-root">
            <g id="tg-edges"></g><g id="tg-nodes"></g><g id="tg-over"></g></g></svg>
          <div class="topo-tip">拖动空白处平移 · 滚轮缩放 · 可拖动节点调整位置 · 点击节点看详情</div>
          <div class="topo-msg hidden" id="topo-msg"></div>
        </div>
       </div>
       <div class="card">
        <div class="topo-list-head">
          <h3>发现的未纳管设备 <span class="badge neu" id="topo-unmanaged-n">0</span></h3>
          <div class="topo-filters">
            <select class="input" id="topo-kind">
              <option value="">全部类型</option><option value="switch">交换机 / 路由器</option>
              <option value="ap">无线 AP</option><option value="endpoint">终端</option>
            </select>
            <input class="input" id="topo-q" placeholder="搜索名称 / 地址 / MAC…" autocomplete="off">
          </div>
        </div>
        <div id="topo-table"></div>
       </div>`;
  const svg = $("#topo-svg"), root = $("#topo-root"), gE = $("#tg-edges"), gN = $("#tg-nodes"),
      gO = $("#tg-over"), wrap = $("#topo-wrap");
  let topo = null, nodes = new Map(), edges = [];
  let k = 1, tx = 0, ty = 0, drag = null, hoverKey = "", viewTouched = false;
  let overCards = [];                 // 判断连线有没有被卡片挡住时用的全部节点(每次重画连线时更新)

  $("#topo-refresh").onclick = load;
  $("#topo-kind").onchange = renderTable;
  $("#topo-q").oninput = debounce(renderTable, 150);
  $("#topo-fit").onclick = () => fit();
  $("#topo-endpoints").onchange = e => {
    showEndpoints = e.target.checked;
    localStorage.setItem("ipam_topo_ep", showEndpoints ? "1" : "0");
    hoverKey = "";
    tipOff();
    build(); layout(); draw(); fit(); hint();
  };
  $("#topo-zoom-in").onclick = () => zoomAt(1.25);
  $("#topo-zoom-out").onclick = () => zoomAt(0.8);

  function build() {
    nodes = new Map();
    (topo.managed || []).forEach(m => nodes.set("m:" + m.id, {
      key: "m:" + m.id, managed: true, name: m.name, ip: m.ip || "", kind: "managed",
      sub: [m.vendor_label, `${m.ports_up}/${m.ports_total} up`].filter(Boolean).join(" · "),
      x: 0, y: 0, deg: 0, data: m }));
    (topo.unmanaged || []).forEach(u => {
      if (!showEndpoints && u.kind === "endpoint") return;
      nodes.set(u.key, {
      key: u.key, managed: false, name: u.display_name || u.name, ip: u.mgmt || "", kind: u.kind,
      sub: [u.vendor_label || "厂商未知", u.host_count ? `下挂 ${u.host_count} 台` : "",
            u.kind !== "switch" ? (TOPO_KIND[u.kind] || {}).short : ""].filter(Boolean).join(" · "),
      x: 0, y: 0, deg: 0, data: u });
    });
    const keyOf = r => r.type === "managed" ? "m:" + r.id : r.key;
    edges = (topo.edges || []).map(e => ({ a: keyOf(e.src), b: keyOf(e.dst), pa: e.src_port || "",
      pb: e.dst_port || "", both: !!e.both_ways }))
      .filter(e => nodes.has(e.a) && nodes.has(e.b));
  }

  /* 布局:每个连通分量从「连线最多的已纳管交换机」出发按 BFS 分层。
     - 一般的树:分层布局,自左向右排列,同一层放不下时折成几列;两遍重心排序让相连的节点排在相近的行。
       每列放几个节点(3~9)按画布的宽高比挑——选一个放进去之后缩放最大的
     - 单汇聚的星型(根 + 一圈邻居,≥7 个):邻居沿一个圆角矩形环排在四周,连线从汇聚节点的四个方向
       放射状引出——不会从别的卡片后面穿过,端口标签也不会全挤在一条侧边上 */
  function layout() {
    const adj = new Map([...nodes.keys()].map(k2 => [k2, new Set()]));
    edges.forEach(e => { adj.get(e.a).add(e.b); adj.get(e.b).add(e.a); });
    nodes.forEach(n => { n.deg = adj.get(n.key).size; });
    const COL = TG_NW + 104, ROW = TG_NH + 40, GAP = 40, seen = new Set(), comps = [], lone = [];
    for (;;) {
      let start = null;
      nodes.forEach(n => {
        if (seen.has(n.key)) return;
        if (!start || n.managed > start.managed || (n.managed === start.managed && n.deg > start.deg)) start = n;
      });
      if (!start) break;
      if (!start.deg) { seen.add(start.key); lone.push(start.key); continue; }   /* 没有连线的孤立节点 */
      const levels = [[start.key]], dist = new Map([[start.key, 0]]);
      for (let li = 0; li < levels.length; li++) {
        const next = [];
        levels[li].forEach(key => adj.get(key).forEach(nb => {
          if (!dist.has(nb)) { dist.set(nb, li + 1); next.push(nb); }
        }));
        if (next.length) levels.push(next);
      }
      levels.forEach(lv => lv.forEach(key => seen.add(key)));
      comps.push(levels);
    }
    const box = wrap.getBoundingClientRect();
    const W = Math.max(320, box.width - 70), H = Math.max(240, box.height - 60);
    const isStar = lvs => lvs.length === 2 && lvs[1].length >= 7;
    const layers = comps.filter(lvs => !isStar(lvs));

    /* 两遍重心排序:相连的节点尽量排在相近的行,减少连线交叉 */
    const pos = new Map();
    const remember = lvs => lvs.forEach(lv => lv.forEach((key, i) => pos.set(key, i)));
    const bary = (key, lv) => {
      const ps = lv.filter(p => adj.get(key).has(p)).map(p => pos.get(p));
      return ps.length ? ps.reduce((a, b) => a + b, 0) / ps.length : pos.get(key);
    };
    layers.forEach(lvs => {
      remember(lvs);
      for (let pass = 0; pass < 2 && lvs.length > 1; pass++) {
        for (let li = 1; li < lvs.length; li++)
          lvs[li].sort((a, b) => bary(a, lvs[li - 1]) - bary(b, lvs[li - 1]));
        for (let li = lvs.length - 2; li >= 1; li--)
          lvs[li].sort((a, b) => bary(a, lvs[li + 1]) - bary(b, lvs[li + 1]));
        remember(lvs);
      }
    });
    const colsOf = r => layers.reduce((s, lvs) => s + lvs.reduce((a, lv) => a + Math.ceil(lv.length / r), 0), 0);
    const rowsOf = r => layers.reduce((m, lvs) => Math.max(m, ...lvs.map(lv => Math.min(lv.length, r))), 1);
    const extent = (n, size, gap) => Math.max(size, (n - 1) * gap + size);   /* n 列 / 行占的总长 */
    let MAXROWS = 6, best = 0;
    for (let r = 3; r <= 9; r++) {
      const z = Math.min(W / (extent(colsOf(r), TG_NW, COL) + (layers.length - 1) * GAP),
                         H / extent(rowsOf(r), TG_NH, ROW));
      if (z > best + 1e-6) { best = z; MAXROWS = r; }
    }

    /* 圆角矩形环:半宽 A、半高 B、圆角半径 c;弧长参数 s=0 从顶边左端出发,屏幕上顺时针走一圈
       (顶边向右 → 右边向下 → 底边向左 → 左边向上)。返回坐标和切线方向 { x, y, tx, ty } */
    function ringAt(A, B, c, s) {
      const hu = Math.max(0, A - c), hv = Math.max(0, B - c), q = Math.PI * c / 2;
      const P = 4 * (q + hu + hv);
      s = ((s % P) + P) % P;
      const corner = (cx, cy, a0) => { const a = a0 + s / c; return { x: cx + c * Math.cos(a), y: cy + c * Math.sin(a), tx: -Math.sin(a), ty: Math.cos(a) }; };
      const seg = (len, f) => { if (s <= len) return f(); s -= len; return null; };
      return seg(2 * hu, () => ({ x: -hu + s, y: -B, tx: 1, ty: 0 }))
        || seg(q, () => corner(hu, -hv, -Math.PI / 2))
        || seg(2 * hv, () => ({ x: A, y: -hv + s, tx: 0, ty: 1 }))
        || seg(q, () => corner(hu, hv, 0))
        || seg(2 * hu, () => ({ x: hu - s, y: B, tx: -1, ty: 0 }))
        || seg(q, () => corner(-hu, hv, Math.PI / 2))
        || seg(2 * hv, () => ({ x: -A, y: hv - s, tx: 0, ty: -1 }))
        || seg(q, () => corner(-hu, -hv, Math.PI))
        || { x: -hu, y: -B, tx: 1, ty: 0 };
    }
    /* n 张卡片沿环排开:相邻两张沿环至少隔开 gap。卡片沿切线方向占的长度 = 宽·|tx| + 高·|ty|,
       跟它落在环的哪个方位有关(顶边 / 底边占 178,左右两侧只占 66),所以迭代几轮 */
    function ringPlace(n, A, B, c, gap) {
      const P = 4 * (Math.PI * c / 2 + Math.max(0, A - c) + Math.max(0, B - c));
      const ext = p => TG_NW * Math.abs(p.tx) + TG_NH * Math.abs(p.ty);
      let pos = Array.from({ length: n }, (_, i) => i * P / n);
      for (let round = 0; round < 10; round++) {
        const pts = pos.map(s => ringAt(A, B, c, s));
        const need = pts.map((p, i) => (ext(p) + ext(pts[(i + 1) % n])) / 2 + gap);
        const total = need.reduce((a, b) => a + b, 0);
        if (total > P) return null;
        const slack = (P - total) / n;
        let s = 0;
        pos = need.map(v => { const at = s; s += v + slack; return at; });
      }
      return pos.map(s => ringAt(A, B, c, s));
    }
    /* 星型分量:根在中间;邻居按类型(交换机 → AP → 其他 → 终端)和名称排好后,从左上角起顺时针放一圈。
       环的宽高跟着画布的宽高比走,在放得下的前提下让缩放最大(二分缩放) */
    function ringStar(levels, W, H) {
      const RANK = { switch: 1, ap: 2, unknown: 3, endpoint: 4 };
      const order = levels[1].slice().sort((a, b) => {
        const x = nodes.get(a), y = nodes.get(b);
        return ((RANK[x.kind] || 3) - (RANK[y.kind] || 3))
          || x.name.localeCompare(y.name, "zh-Hans-CN", { numeric: true });
      });
      const clash = pts => {
        for (let i = 0; i < pts.length; i++) {
          const p = pts[i];
          if (Math.abs(p.x) < TG_NW + 54 && Math.abs(p.y) < TG_NH + 54) return true;   /* 压到中间的根节点 */
          for (let j = 0; j < i; j++) {
            const q = pts[j];
            if (Math.abs(p.x - q.x) < TG_NW + 6 && Math.abs(p.y - q.y) < TG_NH + 6) return true;
          }
        }
        return false;
      };
      const attempt = (A, B) => {
        const c = Math.max(36, Math.min(130, 0.45 * Math.min(A, B)));
        const pts = ringPlace(order.length, A, B, c, 30);
        return pts && !clash(pts) ? pts : null;
      };
      const size = z => [W / (2 * z) - TG_NW / 2, H / (2 * z) - TG_NH / 2];
      let pts = null;
      if (attempt(...size(0.2))) {
        let lo = 0.2, hi = 1.3;
        for (let i = 0; i < 16; i++) {
          const mid = (lo + hi) / 2;
          if (attempt(...size(mid))) lo = mid; else hi = mid;
        }
        pts = attempt(...size(lo * 0.96)) || attempt(...size(lo));
      } else {
        let A = TG_NW * 2, B = TG_NH * 2;      /* 邻居极多(上百台):一圈圈放大环直到放得下 */
        for (let i = 0; i < 40 && !pts; i++, A *= 1.12, B *= 1.12) pts = attempt(A, B);
      }
      if (!pts) pts = order.map((_, i) => ({ x: (i % 12) * (TG_NW + 40), y: Math.floor(i / 12) * (TG_NH + 40) }));
      const root = nodes.get(levels[0][0]);
      root.x = root.y = 0;
      order.forEach((key, i) => { nodes.get(key).x = pts[i].x; nodes.get(key).y = pts[i].y; });
    }

    let x0 = 0;
    const shift = (keys, dx) => keys.forEach(k2 => { nodes.get(k2).x += dx; });
    comps.forEach(levels => {
      if (isStar(levels)) {
        ringStar(levels, W, H);
        const half = levels[1].reduce((m, key) => Math.max(m, Math.abs(nodes.get(key).x)), 0) + TG_NW / 2;
        shift(levels[0].concat(levels[1]), x0 + half);
        x0 += 2 * half + GAP;
        return;
      }
      const maxRows = Math.max(...levels.map(lv => Math.min(lv.length, MAXROWS)));
      let x = x0;
      levels.forEach(lv => {
        lv.forEach((key, i) => {
          const n = nodes.get(key), c = Math.floor(i / MAXROWS);
          const cnt = Math.min(lv.length - c * MAXROWS, MAXROWS);
          n.x = x + c * COL + TG_NW / 2;
          n.y = (i % MAXROWS + (maxRows - cnt) / 2) * ROW + TG_NH / 2 - maxRows * ROW / 2;
        });
        x += Math.ceil(lv.length / MAXROWS) * COL;
      });
      x0 = x + GAP;
    });
    lone.forEach((key, i) => { const n = nodes.get(key); n.x = x0 + i * COL + TG_NW / 2; n.y = TG_NH / 2; });
  }

  /* 端口名用缩写显示(完整名称在表格和详情里),对端端口是 MAC 的终端不标 */
  function tgPort(p) {
    const s = String(p || "");
    if (/^[0-9a-f]{4}[-.]?[0-9a-f]{4}[-.]?[0-9a-f]{4}$/i.test(s)) return "";
    return s.replace(/^(Ten-GigabitEthernet|TenGigabitEthernet|XGigabitEthernet)/i, "XGE")
      .replace(/^GigabitEthernet/i, "GE").replace(/^FastEthernet/i, "FE").replace(/^Ethernet/i, "Eth")
      .replace(/^(Bridge-Aggregation|Route-Aggregation)/i, m => m.toUpperCase().startsWith("B") ? "BAGG" : "RAGG")
      .replace(/^(Port-channel|PortChannel)/i, "Po");
  }

  /* 每张卡片有四个可引出连线的侧边:r 右 / l 左 / t 上 / b 下。节点朝另一端方向的那一侧引出,
     控制点沿该侧的外法线伸出,曲线始终在两张卡片之间的区域里 */
  const TG_NORMAL = { r: [1, 0], l: [-1, 0], t: [0, -1], b: [0, 1] };
  const tgSide = (n, ox, oy) => {
    const dx = ox - n.x, dy = oy - n.y;
    return Math.abs(dx) * TG_NH >= Math.abs(dy) * TG_NW ? (dx > 0 ? "r" : "l") : (dy > 0 ? "b" : "t");
  };
  const tgAnchor = (n, side, off) => side === "r" ? [n.x + TG_NW / 2, n.y + off]
    : side === "l" ? [n.x - TG_NW / 2, n.y + off]
    : side === "t" ? [n.x + off, n.y - TG_NH / 2] : [n.x + off, n.y + TG_NH / 2];

  function edgeSvg(e, idx) {
    const A = nodes.get(e.a), B = nodes.get(e.b);
    const na = TG_NORMAL[e.sa], nb = TG_NORMAL[e.sb];
    const [sx, sy] = tgAnchor(A, e.sa, e.aoff), [dx, dy] = tgAnchor(B, e.sb, e.boff);
    const aH = na[0] !== 0, bH = nb[0] !== 0;                 /* 本端 / 对端引出方向是不是横向 */
    const spanX = Math.abs(dx - sx), spanY = Math.abs(dy - sy);
    const ba = Math.max(aH ? 34 : 28, (aH ? spanX : spanY) / 2), bb = Math.max(bH ? 34 : 28, (bH ? spanX : spanY) / 2);
    const c1x = sx + na[0] * ba, c1y = sy + na[1] * ba, c2x = dx + nb[0] * bb, c2y = dy + nb[1] * bb;
    const path = `M${sx} ${sy} C${c1x} ${c1y}, ${c2x} ${c2y}, ${dx} ${dy}`;
    const at = t => {
      const u = 1 - t;
      return [u * u * u * sx + 3 * u * u * t * c1x + 3 * u * t * t * c2x + t * t * t * dx,
              u * u * u * sy + 3 * u * u * t * c1y + 3 * u * t * t * c2y + t * t * t * dy];
    };
    /* 这条线从别的卡片后面穿过的部分记下来,稍后在卡片上方补描(见 overSvg) */
    const P0 = [sx, sy], P1 = [c1x, c1y], P2 = [c2x, c2y], P3 = [dx, dy];
    const lerp = (p, q, t) => [p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t];
    const split = (p0, p1, p2, p3, t) => {
      const q0 = lerp(p0, p1, t), q1 = lerp(p1, p2, t), q2 = lerp(p2, p3, t);
      const r0 = lerp(q0, q1, t), r1 = lerp(q1, q2, t), s = lerp(r0, r1, t);
      return [[p0, q0, r0, s], [s, r1, q2, p3]];
    };
    const blocked = (x, y) => overCards.some(n => n.key !== e.a && n.key !== e.b
      && Math.abs(x - n.x) < TG_NW / 2 + 3 && Math.abs(y - n.y) < TG_NH / 2 + 3);
    e.over = "";
    for (let i = 0, run = -1; i <= 44; i++) {
      const t = i / 44, occ = i < 44 && blocked(...at(t));
      if (occ && run < 0) run = t;
      else if (!occ && run >= 0) {
        const t1 = Math.max(0, run - 0.02), t2 = Math.min(1, t + 0.02);
        let seg = split(P0, P1, P2, P3, t1)[1];                  // 截取原曲线上 [t1, t2] 这一段
        if (t2 < 1) seg = split(...seg, (t2 - t1) / (1 - t1))[0];
        e.over += `M${seg[0][0]} ${seg[0][1]} C${seg[1][0]} ${seg[1][1]}, ${seg[2][0]} ${seg[2][1]}, ${seg[3][0]} ${seg[3][1]}`;
        run = -1;
      }
    }
    /* 从同一侧边引出的线太多(横向 ≥5 条、纵向 ≥4 条)时端口标签默认不标,悬停时再沿线显示 */
    const busyA = e.an >= (aH ? 5 : 4), busyB = e.bn >= (bH ? 5 : 4), right = dx >= sx;
    let la, lb;
    if (busyA) { const p = at(0.3); la = { x: p[0] + (right ? 5 : -5), y: p[1] - 5, anchor: right ? "start" : "end" }; }
    else if (e.sa === "r") la = { x: sx + 5, y: sy - 5, anchor: "start" };
    else if (e.sa === "l") la = { x: sx - 5, y: sy - 5, anchor: "end" };
    /* 纵向引出的几条线只隔十几像素,标签都写在右边会叠成一团:从右往左每条往外错开一级 */
    else la = { x: sx + 7, y: sy + (e.sa === "t" ? -6 : 13) + (e.sa === "t" ? -11 : 11) * (e.an - 1 - (e.arow || 0)), anchor: "start" };
    if (busyB) { const p = at(0.7); lb = { x: p[0] + (right ? -5 : 5), y: p[1] + 12, anchor: right ? "end" : "start" }; }
    else if (e.sb === "l") lb = { x: dx - 5, y: dy + 12, anchor: "end" };
    else if (e.sb === "r") lb = { x: dx + 5, y: dy + 12, anchor: "start" };
    else lb = { x: dx + 7, y: dy + (e.sb === "t" ? -6 : 13) + (e.sb === "t" ? -11 : 11) * (e.bn - 1 - (e.brow || 0)), anchor: "start" };
    /* 本端端口标在线的上方,对端端口标在下方 */
    const label = (port, p, busy) => port
      ? `<text class="tg-lab${busy ? " busy" : ""}" x="${p.x}" y="${p.y}" text-anchor="${p.anchor}">${esc(tgClip(tgPort(port), 14))}</text>` : "";
    return `<g class="tg-edge ${e.both ? "both" : "one"}" data-a="${esc(e.a)}" data-b="${esc(e.b)}" data-e="${idx}">
      <path class="tg-hit" d="${path}"/><path d="${path}"/>${label(e.pa, la, busyA)}${label(e.pb, lb, busyB)}</g>`;
  }

  /* 被别的卡片挡住的线段在卡片上方用细线补描一遍:不然线"消失"在一张卡片后面,看上去像是连到了它上面 */
  function overSvg(e, idx) {
    return e.over ? `<path class="tg-edge tg-seg ${e.both ? "both" : "one"}" data-a="${esc(e.a)}" data-b="${esc(e.b)}" data-e="${idx}" d="${e.over}"/>` : "";
  }

  /* 悬停提示用页面自己的样式(不用 SVG 的 <title>:浏览器原生提示在按下、拖动时会反复弹出收起) */
  function nodeTip(n) {
    const d = n.data, row = (k, v) => `<div class="tt-row"><span>${k}</span><b>${v}</b></div>`;
    const kind = n.managed ? TOPO_KIND.managed : (TOPO_KIND[n.kind] || TOPO_KIND.unknown);
    let html = `<div class="tt-ip">${esc(n.name)}<span class="tt-tag tg">${kind.text}</span></div>`
      + row("管理地址", esc(n.ip || (n.managed ? "未配置" : "未发现")))
      + row("厂商", esc(d.vendor_label || (n.managed ? "—" : "未知")));
    if (n.managed) {
      html += row("端口 up", `${d.ports_up} / ${d.ports_total}`) + row("LLDP 邻居", d.lldp_count)
        + `<div class="tt-sep"></div>`
        + row("最近采集", d.last_collect_at ? `${d.last_ok ? "成功" : "失败"} · ${fmtDT(d.last_collect_at)}` : "从未采集");
    } else {
      html += row("类型依据", esc(TOPO_KIND_SRC[d.kind_source] || "—"));
      if (d.host_count) html += row("下挂终端", `${d.host_count} 台`);
      const canAdopt = d.vendor_supported && d.kind !== "endpoint";
      html += `<div class="tt-sep"></div><div class="tt-hint">点击查看详情${canAdopt ? "或加入管理" : ""}</div>`;
    }
    return html;
  }
  function edgeTip(e) {
    const A = nodes.get(e.a), B = nodes.get(e.b), port = p => `<span class="mono" style="color:var(--cyan)">${esc(p || "—")}</span>`;
    return `<div style="font-weight:600">${esc(A.name)} ${port(e.pa)} <span style="color:var(--muted)">→</span> ${esc(B.name)} ${port(e.pb)}</div>
      <div class="tt-row"><span>连线</span><b>${e.both ? "两端互见" : "仅 " + esc(A.name) + " 上报"}</b></div>
      <div class="tt-sep"></div><div class="tt-hint">悬停节点可高亮它的全部连线</div>`;
  }

  function nodeSvg(n) {
    const cls = n.managed ? "managed" : (n.kind === "switch" ? "unmanaged" : n.kind);
    return `<g class="tg-node ${cls}" data-key="${esc(n.key)}"
        transform="translate(${n.x - TG_NW / 2},${n.y - TG_NH / 2})">
      <rect width="${TG_NW}" height="${TG_NH}" rx="11"/>
      <rect class="tg-stripe" x="0" y="13" width="4" height="${TG_NH - 26}" rx="2"/>
      <text class="tg-name" x="14" y="22">${esc(tgClip(n.name, 22))}</text>
      <text class="tg-sub" x="14" y="39">${esc(tgClip(n.sub, 25))}</text>
      <text class="tg-ip" x="14" y="55">${esc(tgClip(n.ip || (n.managed ? "未配置地址" : "未发现管理地址"), 25))}</text>
    </g>`;
  }

  /* 每条连线从节点的哪一侧出、落到哪一侧:同一侧的多条线按「另一端的高低」排序后,
     在卡片侧边上均匀错开——同一对节点间的多条链路(堆叠线、聚合成员口)因此并排分开 */
  function drawEdges() {
    overCards = [...nodes.values()];
    const groups = {};
    const put = (gk, which, e) => { (groups[gk] = groups[gk] || []).push([which, e]); };
    edges.forEach(e => {
      const A = nodes.get(e.a), B = nodes.get(e.b);
      e.sa = tgSide(A, B.x, B.y);
      e.sb = tgSide(B, A.x, A.y);
      put(e.a + "|" + e.sa, "a", e);
      put(e.b + "|" + e.sb, "b", e);
    });
    Object.keys(groups).forEach(gk => {
      const list = groups[gk], vertical = gk.endsWith("|t") || gk.endsWith("|b");
      const other = it => nodes.get(it[0] === "a" ? it[1].b : it[1].a);
      list.sort((x, y) => (vertical ? other(x).x - other(y).x : other(x).y - other(y).y));
      const step = Math.min(15, 52 / list.length);
      list.forEach((it, i) => {
        const e = it[1];
        e[it[0] + "n"] = list.length;
        e[it[0] + "off"] = (i - (list.length - 1) / 2) * step;
        e[it[0] + "row"] = i;          // 在这一侧里从左数第几条
      });
    });
    gE.innerHTML = edges.map(edgeSvg).join("");
    gO.innerHTML = edges.map(overSvg).join("");
    if (hoverKey) setDim(hoverKey);     /* 连线是整组重建的:把悬停高亮 / 淡出状态补回去 */
  }
  function draw() {
    drawEdges();
    gN.innerHTML = [...nodes.values()].map(nodeSvg).join("");
  }

  function apply() {
    root.setAttribute("transform", `translate(${tx} ${ty}) scale(${k})`);
    const z = $("#topo-zoom");
    if (z) z.textContent = Math.round(k * 100) + "%";
  }
  function fit() {
    viewTouched = false;
    const box = wrap.getBoundingClientRect();
    if (!nodes.size) { k = 1; tx = box.width / 2; ty = box.height / 2; apply(); return; }
    let x1 = Infinity, y1 = Infinity, x2 = -Infinity, y2 = -Infinity;
    nodes.forEach(n => {
      x1 = Math.min(x1, n.x - TG_NW / 2); x2 = Math.max(x2, n.x + TG_NW / 2);
      y1 = Math.min(y1, n.y - TG_NH / 2); y2 = Math.max(y2, n.y + TG_NH / 2);
    });
    k = Math.max(0.2, Math.min(1.3, (box.width - 70) / (x2 - x1), (box.height - 60) / (y2 - y1)));
    tx = (box.width - (x2 - x1) * k) / 2 - x1 * k;
    ty = (box.height - (y2 - y1) * k) / 2 - y1 * k;
    apply();
  }
  function zoomAt(f, cx, cy) {
    const box = wrap.getBoundingClientRect();
    if (cx === undefined) cx = box.width / 2;
    if (cy === undefined) cy = box.height / 2;
    const nk = Math.max(0.15, Math.min(3, k * f));
    tx = cx - (cx - tx) * (nk / k); ty = cy - (cy - ty) * (nk / k); k = nk;
    viewTouched = true;
    tipOff();
    apply();
  }

  /* 窗口大小变化:没手动平移 / 缩放过就重新排布并适应窗口;已经调整过视角的保持原样。
     页面切走后(svg 已不在文档里)自行解除监听 */
  const onResize = () => {
    if (!document.body.contains(svg)) { window.removeEventListener("resize", onResize); return; }
    if (viewTouched) return;
    layout();
    draw();
    fit();
  };
  window.addEventListener("resize", onResize);

  svg.addEventListener("wheel", e => {
    e.preventDefault();
    const r = svg.getBoundingClientRect();
    zoomAt(Math.exp(-e.deltaY * 0.0016), e.clientX - r.left, e.clientY - r.top);
  }, { passive: false });

  /* 悬停提示:停在节点 / 连线上稍作停留才出现,跟着鼠标走;按下、拖动、缩放、打开弹窗时立即收起 */
  let tipTimer = 0, pt = { x: 0, y: 0 }, tipHtml = "";
  function tipOff() { clearTimeout(tipTimer); tipTimer = 0; tipHtml = ""; hideTooltip(); }

  /* 指针:按在节点上 = 拖动节点(没拖动就是点击),按在空白处 = 平移画布 */
  svg.addEventListener("pointerdown", e => {
    if (e.button !== 0) return;          /* 只响应左键:右键菜单、中键滚动不触发拖动 */
    tipOff();
    const g = e.target.closest(".tg-node");
    drag = { x0: e.clientX, y0: e.clientY, tx0: tx, ty0: ty, moved: false,
      el: g, node: g ? nodes.get(g.dataset.key) : null, nx0: 0, ny0: 0 };
    if (drag.node) { drag.nx0 = drag.node.x; drag.ny0 = drag.node.y; }
    else svg.classList.add("panning");
    try { svg.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
  });
  svg.addEventListener("pointermove", e => {
    if (!drag) { highlight(e); return; }
    const dx = e.clientX - drag.x0, dy = e.clientY - drag.y0;
    if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
    if (drag.moved) viewTouched = true;
    if (drag.node) {
      drag.node.x = drag.nx0 + dx / k; drag.node.y = drag.ny0 + dy / k;
      drag.el.setAttribute("transform", `translate(${drag.node.x - TG_NW / 2},${drag.node.y - TG_NH / 2})`);
      drawEdges();
    } else { tx = drag.tx0 + dx; ty = drag.ty0 + dy; apply(); }
  });
  const endDrag = () => { drag = null; svg.classList.remove("panning"); };
  svg.addEventListener("pointerup", () => {
    const d = drag;
    endDrag();
    if (d && d.node && !d.moved) {
      hoverKey = "";                     /* 弹窗盖住画布:先还原高亮,免得关闭弹窗后还停在旧状态 */
      setDim("");
      openNode(d.node);
    }
  });
  svg.addEventListener("pointercancel", endDrag);
  svg.addEventListener("pointerleave", () => {
    if (!drag) { hoverKey = ""; tipOff(); setDim(""); }
  });

  /* 悬停节点:它与直接相连的节点、连线保持高亮(并显示被隐藏的端口标签),其余淡出;
     悬停连线:只亮这一条和它的两端 */
  function setDim(key) {
    const near = new Set(), edgeNo = key && key[0] === "e" ? key.slice(1) : "";
    if (edgeNo) { const e = edges[+edgeNo]; if (e) { near.add(e.a); near.add(e.b); } else key = ""; }
    else if (key) $$(".tg-edge", svg).forEach(el => {
      if (el.dataset.a === key || el.dataset.b === key) { near.add(el.dataset.a); near.add(el.dataset.b); }
    });
    $$(".tg-node, .tg-edge", svg).forEach(el => {
      const isEdge = el.classList.contains("tg-edge");
      const on = !key || (isEdge ? (edgeNo ? el.dataset.e === edgeNo : el.dataset.a === key || el.dataset.b === key)
                                 : near.has(el.dataset.key));
      el.classList.toggle("tg-off", !on);
      el.classList.toggle("tg-on", !!key && isEdge && on);
    });
  }
  function highlight(e) {
    const g = e.target.closest(".tg-node"), eg = g ? null : e.target.closest(".tg-edge");
    const key = g ? g.dataset.key : eg ? "e" + eg.dataset.e : "";
    pt = { x: e.clientX, y: e.clientY };
    if (key === hoverKey) {
      if (tipHtml) showTooltip(pt.x, pt.y, tipHtml);
      return;
    }
    hoverKey = key;
    setDim(key);
    clearTimeout(tipTimer);
    hideTooltip();
    tipHtml = "";
    if (!key) return;
    const html = g ? nodeTip(nodes.get(key)) : edgeTip(edges[+eg.dataset.e]);
    tipTimer = setTimeout(() => { tipHtml = html; showTooltip(pt.x, pt.y, html); }, 420);
  }

  function hint() {
    const hidden = showEndpoints ? 0 : (topo.unmanaged || []).filter(u => u.kind === "endpoint").length;
    $(".topo-tip", wrap).textContent = (hidden ? `已隐藏 ${hidden} 台终端 · ` : "")
      + "拖动空白处平移 · 滚轮缩放 · 可拖动节点调整位置 · 点击节点看详情";
  }

  function message() {
    const msg = $("#topo-msg");
    if (!(topo.managed || []).length) {
      msg.className = "topo-msg";
      msg.innerHTML = `<div class="empty-icon">◈</div><p>还没有纳管的交换机</p>
        <button class="btn btn-primary" onclick="location.hash='#/app/switches'">去添加交换机</button>`;
    } else if (!edges.length) {
      msg.className = "topo-msg";
      msg.innerHTML = `<div class="empty-icon">◈</div><p>暂无 LLDP 邻居数据</p>
        <p class="topo-sub">采集时会自动读取 LLDP 邻居。请确认交换机已开启 LLDP（华为 / H3C：<span class="mono">lldp enable</span>，思科：<span class="mono">lldp run</span>），然后执行一次采集</p>`;
    } else msg.className = "topo-msg hidden";
  }

  function rowHtml(u) {
    const kd = TOPO_KIND[u.kind] || TOPO_KIND.unknown, mg = TOPO_MGMT[u.mgmt_source];
    const src = TOPO_KIND_SRC[u.kind_source] || "";
    const seen = u.seen_by.map(s => `<div class="topo-seen">
      <a href="javascript:void(0)" class="tg-jump" data-id="${s.switch_id}" data-name="${esc(s.switch_name)}">${esc(s.switch_name)}</a>
      <span class="mono">${esc(s.ifname)}</span>${s.neighbor_port ? ` <span class="muted">→</span> <span class="mono">${esc(s.neighbor_port)}</span>` : ""}</div>`).join("");
    return `<tr>
      <td><b>${esc(u.display_name)}</b>
        ${u.display_name !== u.name ? `<div class="topo-sub">系统名 ${esc(u.name)}</div>` : ""}
        ${u.chassis ? `<div class="mono topo-sub">${fmtMac(u.chassis)}</div>` : ""}</td>
      <td><span class="badge ${kd.cls}" ${src ? `title="${esc(src)}"` : ""}>${kd.text}</span>
        ${src && u.kind_source !== "caps" ? `<div class="topo-sub">${esc(src)}</div>` : ""}</td>
      <td>${u.vendor_label ? esc(u.vendor_label) : '<span class="muted">未知</span>'}${u.vendor_supported ? "" : u.vendor_label ? '<div class="topo-sub">暂不支持采集</div>' : ""}</td>
      <td>${u.mgmt ? `<span class="mono">${esc(u.mgmt)}</span> <span class="badge ${mg ? mg.cls : "neu"}" title="${esc(mg ? mg.tip : "")}">${mg ? mg.text : ""}</span>` : '<span class="muted">未发现</span>'}</td>
      <td class="num">${u.host_count || ""}</td>
      <td>${seen}</td>
      <td style="white-space:nowrap">
        <button class="link-btn act-detail" data-key="${esc(u.key)}">详情${u.host_count ? ` · ${u.host_count} 台终端` : ""}</button><br>
        ${u.vendor_supported && u.kind !== "endpoint" ? `<button class="link-btn act-adopt" data-key="${esc(u.key)}">＋ 加入管理</button>` : ""}
      </td></tr>`;
  }

  function renderTable() {
    const box = $("#topo-table"), list = (topo && topo.unmanaged) || [];
    const kind = $("#topo-kind").value, q = $("#topo-q").value.trim().toLowerCase();
    $("#topo-unmanaged-n").textContent = list.length;
    const rows = list.filter(u => (!kind || u.kind === kind) &&
      (!q || [u.display_name, u.name, u.chassis, u.mgmt, u.vendor_label].join(" ").toLowerCase().includes(q)));
    if (!rows.length) {
      box.innerHTML = `<div class="empty"><div class="empty-icon">◈</div>
        <p>${list.length ? "没有符合筛选条件的设备" : "暂无数据：LLDP 发现的邻居会列在这里（采集时自动获取）"}</p></div>`;
      return;
    }
    box.innerHTML = `<div class="table-wrap"><table class="table">
      <thead><tr><th>设备</th><th>类型</th><th>厂商</th><th>管理地址</th><th style="width:70px">下挂终端</th>
        <th>连接位置（已纳管交换机 · 本端端口 → 对端端口）</th><th style="width:180px">操作</th></tr></thead>
      <tbody>${rows.map(rowHtml).join("")}</tbody></table></div>`;
    $$(".act-detail", box).forEach(b => b.onclick = () => openNeighbor(nodes.get(b.dataset.key)));
    $$(".act-adopt", box).forEach(b => b.onclick = () => adopt(nodes.get(b.dataset.key)));
    $$(".tg-jump", box).forEach(a => a.onclick = () => openPortsModal({ id: a.dataset.id, name: a.dataset.name }));
  }

  /* 「加入管理」:把 LLDP 发现的名称 / 地址 / 厂商 / 连接位置带进添加表单。
     只预填,不会自动登录邻居设备——账号密码需要人工确认后再采集 */
  function adopt(n) {
    const d = n.data;
    openSwitchModal(null, load, {
      name: d.display_name || d.name, ip: d.mgmt || "", vendor: d.vendor || "", noMgmt: !d.mgmt,
      note: ("LLDP 发现：" + d.seen_by.map(s =>
        `${s.switch_name} ${s.ifname}${s.neighbor_port ? "→" + s.neighbor_port : ""}`).join("；")).slice(0, 255),
    });
  }

  function openNode(n) {
    if (n.managed) return openPortsModal({ id: n.data.id, name: n.data.name });
    openNeighbor(n);
  }

  function openNeighbor(n) {
    const d = n.data, kd = TOPO_KIND[d.kind] || TOPO_KIND.unknown, mg = TOPO_MGMT[d.mgmt_source];
    const src = TOPO_KIND_SRC[d.kind_source] || "";
    const canAdopt = d.vendor_supported && d.kind !== "endpoint";
    const seen = d.seen_by.map(s => `<div class="arp-row"><b>${esc(s.switch_name)}</b>
      <span class="mono">${esc(s.ifname)}${s.neighbor_port ? " → " + esc(s.neighbor_port) : ""}</span></div>`).join("");
    const hosts = (d.hosts || []).map(xh => `<tr>
      <td class="mono"><a class="port-ip" href="javascript:void(0)" data-ip="${esc(xh.ip)}">${esc(xh.ip)}</a></td>
      <td class="mono">${fmtMac(xh.mac)}</td><td>${esc(xh.vendor || "—")}</td></tr>`).join("");
    const close = h(`<button class="btn btn-ghost">关闭</button>`);
    const add = h(`<button class="btn btn-primary">＋ 加入管理</button>`);
    const m = openModal({
      title: "LLDP 邻居详情", wide: true,
      body: `
        <div class="arp-box">
          <div class="arp-title">设备</div>
          <div class="arp-row"><b>${esc(d.display_name)}</b>
            <span class="badge ${kd.cls}" ${src ? `title="${esc(src)}"` : ""}>${kd.text}${src && d.kind_source !== "caps" ? " · " + esc(src) : ""}</span></div>
          ${d.display_name !== d.name ? `<div class="arp-row"><span>系统名</span><b>${esc(d.name)}</b></div>` : ""}
          ${d.chassis ? `<div class="arp-row"><span>Chassis ID（MAC）</span><b class="mono">${fmtMac(d.chassis)}</b></div>` : ""}
          <div class="arp-row"><span>厂商</span><b>${d.vendor_label ? esc(d.vendor_label) : "未知"}${d.vendor_supported ? "" : " · 暂不支持采集"}</b></div>
          <div class="arp-row"><span>管理地址</span><b>${d.mgmt
            ? `<span class="mono">${esc(d.mgmt)}</span> <span class="badge ${mg ? mg.cls : "neu"}" title="${esc(mg ? mg.tip : "")}">${mg ? mg.text : ""}</span>`
            : "未发现"}</b></div>
          ${d.desc ? `<div class="arp-row"><span>系统描述</span><b style="text-align:right;max-width:440px;word-break:break-all">${esc(d.desc)}</b></div>` : ""}
        </div>
        <div class="arp-box"><div class="arp-title">被哪些已纳管交换机看到（本端端口 → 对端端口）</div>${seen}</div>
        <div class="arp-box" style="margin-bottom:0">
          <div class="arp-title">下挂终端 ${d.host_count} 台（上联端口学到的 MAC × ARP 表）</div>
          ${hosts ? `<div class="table-wrap"><table class="table">
              <thead><tr><th>IP</th><th>MAC</th><th>厂商</th></tr></thead><tbody>${hosts}</tbody></table></div>
            ${d.host_count > (d.hosts || []).length ? `<div class="topo-sub">仅显示前 ${(d.hosts || []).length} 台</div>` : ""}`
            : `<div class="muted-box">${d.kind === "endpoint" ? "终端设备本身不下挂其他设备" : "暂未关联到终端：需要本端这个口下学到终端 MAC，且终端在 ARP 表里有记录"}</div>`}
        </div>`,
      footer: [close, add],
    });
    close.onclick = closeModal;
    add.style.display = canAdopt ? "" : "none";
    add.onclick = () => adopt(n);
    $$(".port-ip", m.body).forEach(a => a.onclick = e => { e.preventDefault(); jumpToIp(a.dataset.ip); });
  }

  async function load() {
    let data;
    try { data = await api("/api/topology"); } catch (e) { return; }
    topo = data;
    const c = topo.counts || {};
    $("#topo-kpis").innerHTML = [
      `<span><b>${c.managed}</b>已纳管交换机</span>`,
      `<span><b>${c.unmanaged}</b>未纳管邻居<em>其中交换机 / 路由器 ${c.unmanaged_switches} 台</em></span>`,
      `<span><b>${c.edges}</b>拓扑连线</span>`,
      `<span><b>${c.hosts}</b>邻居下挂终端<em>由 MAC 表 × ARP 表关联</em></span>`,
    ].join("<i></i>");
    build();
    layout();
    draw();
    fit();
    message();
    hint();
    renderTable();
  }

  await load();
}

function openSwitchModal(item, onSaved, prefill) {
  const isEdit = !!item;
  const pf = (!isEdit && prefill) || {};   /* 从拓扑页「加入管理」带入:LLDP 发现的信息 */
  const cancel = h(`<button class="btn btn-ghost">取消</button>`);
  const test = h(`<button class="btn btn-ghost">测试连接</button>`);
  const ok = h(`<button class="btn btn-primary">${isEdit ? "保存" : "添加"}</button>`);
  const m = openModal({
    title: isEdit ? "编辑交换机" : (prefill ? "添加交换机 · 来自 LLDP 发现" : "添加交换机"),
    body: `
      <div class="field"><label>名称 *</label><input class="input" id="sw-name" value="${esc(item ? item.name : pf.name || "")}" placeholder="如 SW-Core-01"></div>
      <div style="display:grid;grid-template-columns:1fr 110px;gap:12px">
        <div class="field"><label>管理 IP *</label><input class="input mono" id="sw-ip" value="${esc(item ? item.ip : pf.ip || "")}" placeholder="${pf.noMgmt ? "LLDP 未发现管理地址，请手动填写" : "192.168.0.1"}"></div>
        <div class="field"><label>SSH 端口</label><input class="input num" id="sw-port" value="${item ? item.port : 22}"></div>
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px">
        <div class="field"><label>厂商</label><select class="input" id="sw-vendor">
          <option value="huawei">华为（display arp）</option>
          <option value="h3c">H3C（display arp）</option>
          <option value="cisco">思科（show ip arp）</option>
        </select></div>
        <div class="field"><label>SSH 用户名 *</label><input class="input" id="sw-user" value="${esc(item ? item.username : "")}" placeholder="SSH 登录账号"></div>
      </div>
      <div class="field"><label>SSH 密码 ${isEdit ? "（留空表示不修改）" : "*"}</label><input class="input" id="sw-pass" type="password" placeholder="SSH 登录密码"></div>
      <div class="field"><label>备注</label><input class="input" id="sw-note" value="${esc(item ? item.note || "" : pf.note || "")}" placeholder="位置、用途等"></div>`,
    footer: [cancel, test, ok],
  });
  const vendorSel = $("#sw-vendor", m.body);
  if (item) vendorSel.value = item.vendor;
  else if (pf.vendor && $$("#sw-vendor option", m.body).some(o => o.value === pf.vendor)) vendorSel.value = pf.vendor;
  const collectForm = () => ({
    name: $("#sw-name", m.body).value.trim(),
    ip: $("#sw-ip", m.body).value.trim(),
    port: parseInt($("#sw-port", m.body).value, 10) || 22,
    vendor: $("#sw-vendor", m.body).value,
    username: $("#sw-user", m.body).value.trim(),
    password: $("#sw-pass", m.body).value,
    note: $("#sw-note", m.body).value.trim() || null,
  });
  cancel.onclick = closeModal;
  test.onclick = async () => {
    const b = collectForm();
    if (!b.ip || !b.username || !b.password) { toast("请先填写 IP、用户名和密码", "error"); return; }
    test.disabled = true; test.textContent = "测试中…";
    try {
      await api("/api/switches/test", { method: "POST", body: b });
      toast("SSH 连接成功", "success");
    } catch (e) { /* toast 已弹 */ }
    test.disabled = false; test.textContent = "测试连接";
  };
  ok.onclick = async () => {
    const b = collectForm();
    if (!b.name || !b.ip || !b.username) { toast("请填写名称、管理 IP 和 SSH 用户名", "error"); return; }
    if (!isEdit && !b.password) { toast("请填写 SSH 密码", "error"); return; }
    const body = Object.assign({ enabled: true }, b);
    try {
      if (isEdit) await api(`/api/switches/${item.id}`, { method: "PUT", body });
      else await api("/api/switches", { method: "POST", body });
      toast(isEdit ? "已保存" : "交换机已添加，可点击「采集」获取 ARP 表", "success");
      closeModal();
      onSaved && onSaved();
    } catch (e) { /* toast 已弹 */ }
  };
  /* 名称 / 地址 / 厂商 / 备注已带入,光标停在用户名;不会自动登录邻居设备 */
  if (!isEdit && prefill) $("#sw-user", m.body).focus();
}

/* 端口视图 + 接线表:端口 up/down、MAC 明细(IP/厂商/在线)、LLDP 邻居 */
async function openPortsModal(sw) {
  const m = openModal({
    title: `端口视图 · ${sw.name}`,
    wide: true,
    body: `<div id="ports-body">加载中…</div>`,
  });
  try {
    const r = await api(`/api/switches/${sw.id}/ports`);
    const t = r.totals || {};
    const rows = (r.ports || []).map(p => `
      <tr class="${p.link === "down" ? "tr-muted" : ""}">
        <td class="mono"><b>${esc(p.ifname)}</b></td>
        <td>${p.link === "up" ? '<span class="badge ok">up</span>' : '<span class="badge neu">down</span>'}</td>
        <td class="num">${p.pvid || "—"}</td>
        <td>
          ${p.lldp.length ? p.lldp.map(l => {
            /* 邻居的管理地址 / 厂商来自 LLDP 详细信息(v1.15 起),老数据为空 */
            const extra = [l.vendor_label, l.mgmt].filter(Boolean).join(" · ");
            return `<div class="port-lldp">⇄ ${esc(l.name)}${l.port ? ` <span class="mono" style="color:var(--dim)">${esc(l.port)}</span>` : ""}${extra ? ` <span class="port-vendor">${esc(extra)}</span>` : ""}</div>`;
          }).join("") : ""}
          ${p.macs.length ? p.macs.slice(0, 6).map(x => `
            <div class="port-mac">
              ${(x.ips || []).length
                ? x.ips.map(i => `<a class="mono port-ip" href="javascript:void(0)" data-ip="${esc(i.ip)}">${esc(i.ip)}</a>`).join(" ")
                : `<span class="mono">${fmtMac(x.mac)}</span>`}
              ${x.vendor ? `<span class="port-vendor">${esc(x.vendor)}</span>` : ""}
            </div>`).join("") + (p.macs.length > 6 ? `<div style="font-size:11.5px;color:var(--dim)">… 共 ${p.macs.length} 个 MAC</div>` : "")
            : `<span style="color:var(--dim)">—</span>`}
        </td>
        <td class="num">${p.macs.length || ""}</td>
        <td class="port-note-cell" style="cursor:pointer;min-width:110px" data-ifname="${esc(p.ifname)}" data-cur="${esc(p.remark || "")}"
            title="点击编辑端口用途备注">${p.remark
          ? esc(p.remark)
          : `<span style="color:var(--dim)">＋ 备注</span>`}</td>
      </tr>`).join("") || `<tr><td colspan="6" style="text-align:center;color:var(--dim);padding:24px">
        暂无端口数据(采集时自动获取 display interface brief / mac-address / lldp)</td></tr>`;
    $("#ports-body", m.body).innerHTML = `
      <div class="port-stats">
        <span>端口 <b class="num">${t.ports || 0}</b></span>
        <span>up <b class="num" style="color:var(--green)">${t.up || 0}</b></span>
        <span>MAC <b class="num">${t.macs || 0}</b></span>
        <span>LLDP 邻居 <b class="num">${t.lldp || 0}</b></span>
        <span class="port-hint">接线表:端口 → 终端 MAC(IP · 厂商) / LLDP 邻居;点「备注」列标注端口用途</span>
      </div>
      <div class="table-wrap"><table class="table">
        <thead><tr><th>接口</th><th>状态</th><th>PVID</th><th>连接明细</th><th style="width:64px">MAC 数</th><th>用途备注</th></tr></thead>
        <tbody>${rows}</tbody></table></div>`;
    /* 端口备注:点击 → 行内编辑(回车保存 / Esc 取消 / 失焦保存);
       备注独立存放,采集覆盖端口表不影响 */
    $$(".port-note-cell", m.body).forEach(td => td.onclick = () => {
      if (td.querySelector("input")) return;
      const ifname = td.dataset.ifname;
      const cur = td.dataset.cur || "";
      const restore = v => {
        td.innerHTML = v ? esc(v) : `<span style="color:var(--dim)">＋ 备注</span>`;
        td.dataset.cur = v;
      };
      td.innerHTML = `<input class="input" value="${esc(cur)}"
        style="width:100%;padding:3px 8px;font-size:12.5px">`;
      const input = td.querySelector("input");
      input.focus();
      input.select();
      let done = false;
      const commit = async save => {
        if (done) return;
        done = true;
        const val = save ? input.value.trim() : null;
        if (val === null || val === cur) { restore(cur); return; }
        try {
          const rr = await api(`/api/switches/${sw.id}/ports/note`, {
            method: "PUT", body: { ifname, remark: val } });
          restore(rr.remark);
          toast("备注已保存", "success");
        } catch (e) { restore(cur); }
      };
      input.addEventListener("keydown", e => {
        if (e.key === "Enter") commit(true);
        else if (e.key === "Escape") commit(false);
        e.stopPropagation();
      });
      input.addEventListener("blur", () => commit(true));
    });
    /* 端口里的 IP 点击 → 跳到所属子网网格并高亮(通过全局搜索接口找子网) */
    $$(".port-ip", m.body).forEach(a => a.onclick = async e => {
      e.preventDefault();
      const ip = a.dataset.ip;
      try {
        const s = await api("/api/search?q=" + encodeURIComponent(ip));
        const hit = (s.items || []).find(i => i.ip === ip);
        if (hit && hit.subnet) {
          _pendingHighlight = ip;
          closeModal();
          location.hash = "#/app/subnet/" + hit.subnet.id;
        } else { toast("该 IP 不在任何已登记子网内", "error"); }
      } catch (err) { /* toast 已弹 */ }
    });
  } catch (e) {
    const body = $("#ports-body", m.body);
    if (body) body.textContent = "加载失败：" + (e.message || e);
  }
}

/* CSV 批量导入 IP 登记信息(兼容本系统导出的 CSV 格式) */
function openImportModal(reload) {
  const fileInput = h(`<input type="file" accept=".csv,text/csv" style="display:none">`);
  document.body.appendChild(fileInput);
  fileInput.onchange = () => {
    const f = fileInput.files && fileInput.files[0];
    if (!f) return;
    previewImport(f);
  };

  const cancel = h(`<button class="btn btn-ghost">关闭</button>`);
  const pick = h(`<button class="btn btn-primary">选择 CSV 文件</button>`);
  const m = openModal({
    title: "批量导入 IP 登记",
    wide: true,
    body: `
      <div class="imp-help">
        CSV 第一行为表头,需含 <b>IP</b> 列;可选列:<b>状态</b>(已登记/已保留)、<b>主机名</b>、<b>描述</b>
        以及字段管理中启用的字段列(房间号 / 使用人 等)。<br>
        · 兼容本系统「导出 CSV」的文件,无关列自动忽略<br>
        · IP 必须落在已登记的子网内,不在任何子网的行会失败并列出原因<br>
        · 留空的单元格不会覆盖已有登记值;重复 IP 以最后一次为准
      </div>
      <div id="imp-result"></div>`,
    footer: [cancel, pick],
  });
  pick.onclick = () => fileInput.click();
  cancel.onclick = () => { closeModal(); fileInput.remove(); };

  async function runImport(f) {
    const box = $("#imp-result", m.body);
    box.innerHTML = `<div class="muted" style="padding:10px 0">正在导入 ${esc(f.name)} …</div>`;
    const fd = new FormData();
    fd.append("file", f, f.name);
    try {
      const res = await fetch("/api/subnets/import", {
        method: "POST",
        headers: { Authorization: "Bearer " + store.token },
        body: fd,
      });
      const r = await res.json();
      if (!res.ok) { toast(r.detail || "导入失败", "error"); return; }
      const failed = r.failed || [];
      box.innerHTML = `
        <div class="imp-ok">导入完成:成功 <b class="num">${r.ok}</b> 条,跳过 ${r.skipped} 条,失败 ${failed.length} 条</div>
        ${failed.length ? `<div class="imp-fail"><b>失败明细:</b>${failed.map(x =>
          `<div>第 ${x.line} 行 · ${esc(x.ip || "—")} — ${esc(x.reason)}</div>`).join("")}</div>` : ""}
        ${r.ok ? `<div class="muted" style="margin-top:8px;font-size:12.5px">页面即将刷新…</div>` : ""}`;
      if (r.ok) { reload && reload(); }
    } catch (e) {
      box.innerHTML = `<div class="imp-fail">导入失败:${esc(e.message || e)}</div>`;
    }
  }

  async function previewImport(f) {
    const box = $("#imp-result", m.body);
    box.innerHTML = `<div class="muted" style="padding:10px 0">正在预览 ${esc(f.name)} …</div>`;
    const fd = new FormData();
    fd.append("file", f, f.name);
    try {
      const res = await fetch("/api/subnets/import?preview=true", {
        method: "POST",
        headers: { Authorization: "Bearer " + store.token },
        body: fd,
      });
      const r = await res.json();
      if (!res.ok) { toast(r.detail || "预览失败", "error"); return; }
      const failed = r.failed || [];
      box.innerHTML = `
        <div class="imp-ok">预览：新增 <b class="num">${r.create || 0}</b> 条，更新
          <b class="num">${r.update || 0}</b> 条，跳过 ${r.skipped || 0} 条，失败 ${failed.length} 条</div>
        ${failed.length ? `<div class="imp-fail"><b>失败明细：</b>${failed.map(x =>
          `<div>第 ${x.line} 行 · ${esc(x.ip || "—")} — ${esc(x.reason)}</div>`).join("")}</div>` : ""}
        <button class="btn btn-primary" id="imp-confirm" style="margin-top:10px">确认导入</button>`;
      const confirmBtn = $("#imp-confirm");
      if (confirmBtn) confirmBtn.onclick = () => runImport(f);
    } catch (e) {
      box.innerHTML = `<div class="imp-fail">预览失败：${esc(e.message || e)}</div>`;
    }
  }
}

async function openArpModal(sw) {
  let page = 1, keyword = "";
  const m = openModal({
    title: `ARP 表 · ${sw.name}`,
    wide: true,
    body: `<div class="arp-toolbar">
        <input class="input mono" id="arp-kw" placeholder="搜索 IP 或 MAC…">
        <button class="btn btn-ghost" id="arp-refresh">刷新</button>
      </div><div id="arp-list">加载中…</div>`,
  });
  const kwEl = $("#arp-kw", m.body);
  kwEl.addEventListener("input", debounce(e => { keyword = e.target.value.trim(); page = 1; load(); }, 250));
  $("#arp-refresh", m.body).onclick = () => load();

  async function load() {
    try {
      const r = await api(`/api/switches/${sw.id}/entries?page=${page}&keyword=${encodeURIComponent(keyword)}`);
      const rows = r.items.map(x => `<tr class="${x.conflict ? "tr-conflict" : ""}">
        <td class="mono">${x.conflict ? '<span class="conflict-flag" title="该 IP 在线 MAC 不止一个，疑似冲突">⚠</span> ' : ""}${esc(x.ip)}</td>
        <td class="mono">${fmtMac(x.mac)}</td>
        <td>${esc(x.vendor || "—")}</td>
        <td>${esc(x.vlan || "—")}</td>
        <td>${esc(x.interface || "—")}</td>
        <td>${x.online ? '<span class="badge ok">在线</span>' : `<span class="badge err" title="最近在线 ${fmtDT(x.last_seen_at)}">离线</span>`}</td>
        <td class="mono" style="font-size:12px" title="首次发现该地址的时间">${fmtDT(x.collected_at)}</td>
        <td class="mono" style="font-size:12px">${x.online ? fmtDT(x.last_seen_at) : "—"}</td>
      </tr>`).join("") || `<tr><td colspan="8" style="text-align:center;color:var(--dim);padding:24px">无记录（先执行一次采集）</td></tr>`;
      $("#arp-list", m.body).innerHTML = `<div class="table-wrap"><table class="table">
        <thead><tr><th>IP 地址</th><th>MAC 地址</th><th>厂商</th><th>VLAN</th><th>接口</th><th>状态</th><th>首次发现</th><th>最近采集</th></tr></thead>
        <tbody>${rows}</tbody></table></div>
        <div class="pager">
          <span>共 ${r.total} 条 · 第 ${r.page}/${r.pages || 1} 页</span>
          <div class="pg-btns">
            <button class="btn btn-ghost btn-sm" id="pg-prev" ${page <= 1 ? "disabled" : ""}>上一页</button>
            <button class="btn btn-ghost btn-sm" id="pg-next" ${page >= (r.pages || 1) ? "disabled" : ""}>下一页</button>
          </div>
        </div>`;
      const prev = $("#pg-prev", m.body), next = $("#pg-next", m.body);
      if (prev) prev.onclick = () => { page--; load(); };
      if (next) next.onclick = () => { page++; load(); };
    } catch (e) { /* 已关闭或出错 */ }
  }
  load();
}

async function openLogsModal(sw) {
  const m = openModal({
    title: `采集日志 · ${sw.name}`,
    wide: true,
    body: `加载中…`,
  });
  try {
    const data = await api(`/api/switches/${sw.id}/logs`);
    const logs = data.items || [];
    const rows = logs.map(l => `<tr>
      <td class="mono" style="font-size:12px">${fmtDT(l.created_at)}</td>
      <td><span class="badge ${l.ok ? "ok" : "err"}">${l.ok ? "成功" : "失败"}</span></td>
      <td class="num">${l.entry_count}</td>
      <td class="num">${l.duration_ms} ms</td>
      <td style="max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(l.message || "")}">${esc(l.message || "—")}</td>
    </tr>`).join("") || `<tr><td colspan="5" style="text-align:center;color:var(--dim);padding:24px">暂无日志</td></tr>`;
    m.body.innerHTML = `<div class="table-wrap"><table class="table">
      <thead><tr><th>时间</th><th>结果</th><th>ARP 条目</th><th>耗时</th><th>信息</th></tr></thead>
      <tbody>${rows}</tbody></table></div>`;
  } catch (e) { m.body.innerHTML = `<div class="empty"><p>加载失败</p></div>`; }
}

/* ============================================================
 * 视图：系统设置
 * ============================================================ */
/* ---------------- 版本升级 ---------------- */
function upSize(n) {
  n = Number(n) || 0;
  if (n < 1024) return n + " B";
  if (n < 1048576) return (n / 1024).toFixed(0) + " KB";
  return (n / 1048576).toFixed(1) + " MB";
}

/* 上传升级包。用 XMLHttpRequest 是因为要看上传进度（fetch 拿不到） */
function uploadPackage(file, onProgress) {
  return new Promise((resolve, reject) => {
    const fd = new FormData();
    fd.append("file", file, file.name);
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/upgrade/inspect");
    if (store.token) xhr.setRequestHeader("Authorization", "Bearer " + store.token);
    xhr.upload.onprogress = e => { if (e.lengthComputable) onProgress(Math.round(e.loaded / e.total * 100)); };
    xhr.onerror = () => reject(new Error("上传失败：无法连接服务器"));
    xhr.onload = () => {
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch (e) { /* 不是 JSON */ }
      if (xhr.status !== 200) {
        if (xhr.status === 401) {
          store.token = ""; store.user = null;
          if (location.hash !== "#/login") location.hash = "#/login";
        }
        reject(new Error((data && data.detail) || "上传失败（" + xhr.status + "）"));
        return;
      }
      resolve(data);
    };
    xhr.send(fd);
  });
}

function probeOnce() {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 4000);
  return fetch("/api/setup/status", { cache: "no-store", signal: ctl.signal })
    .then(r => r.ok, () => false)
    .finally(() => clearTimeout(timer));
}

/* 开始升级后盯着服务：先等它停下来，再等它回来，最后等执行器把结果写完 */
async function waitUpgrade(id, onDown, timeoutMs) {
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const t0 = Date.now();
  let down = false;
  while (Date.now() - t0 < (timeoutMs || 10 * 60 * 1000)) {
    const up = await probeOnce();
    if (!up) {
      if (!down) { down = true; onDown(); }
      await sleep(1500);
      continue;
    }
    if (!down) { await sleep(1000); continue; }
    /* 服务回来了：执行器可能还在做最后的检查，再等它把结果落定 */
    const tend = Date.now() + 30000;
    while (Date.now() < tend) {
      try {
        const st = (await api("/api/upgrade/status", { silent: true })).state;
        if (st && st.id === id && ["done", "rolled_back", "failed"].includes(st.stage)) return st;
      } catch (e) { /* 刚起来还没就绪 */ }
      await sleep(1000);
    }
    return { id, stage: "unknown" };
  }
  return null;
}

/* 升级记录：最近 50 次升级 / 回退，谁在什么时候用哪个包做了什么、结果如何 */
async function openUpgradeHistory() {
  let data;
  try { data = await api("/api/upgrade/history", { silent: true }); }
  catch (e) { toast("升级记录读取失败", "error"); return; }
  const stageText = { running: ["执行中", "warn"], done: ["成功", "ok"],
                      rolled_back: ["已回退", "warn"], failed: ["失败", "err"] };
  const rows = (data.items || []).map(x => {
    const st = stageText[x.stage] || [x.stage || "—", "neu"];
    return `<tr>
      <td style="white-space:nowrap;font-size:12px;color:var(--muted)">${esc(fmtDT(x.at))}</td>
      <td>${x.action === "rollback" ? '<span class="badge violet">回退</span>' : '<span class="badge info">升级</span>'}</td>
      <td class="mono" style="font-size:12px;white-space:nowrap">v${esc(x.from_version || "?")} → v${esc(x.to_version || "?")}</td>
      <td>${esc(x.by || "—")}</td>
      <td style="font-size:12px;max-width:250px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap"
          title="${esc(x.package || "")}${x.sha256 ? "  SHA-256 " + esc(x.sha256) : ""}">${esc(x.package || "—")}
        ${x.signature === "verified" ? ' <span class="badge ok">已签名</span>' : ""}
        ${x.verified ? ' <span class="badge ok">已校验</span>' : ""}</td>
      <td class="mono" style="font-size:12px">${esc(x.backup || "—")}</td>
      <td style="min-width:150px"><span class="badge ${st[1]}">${st[0]}</span>
        ${x.message && x.stage !== "done" ? `<div style="font-size:12px;color:var(--muted);max-width:240px">${esc(String(x.message).split("\n")[0])}</div>` : ""}</td>
    </tr>`;
  }).join("");
  const items = data.items || [];
  const close = h(`<button class="btn btn-ghost">关闭</button>`);
  const m = openModal({
    title: "升级记录（最近 50 次）", wide: true,
    body: items.length
      ? `<div class="table-wrap"><table class="table">
          <thead><tr><th>时间</th><th>操作</th><th>版本</th><th>操作人</th><th>升级包</th><th>操作前的备份</th><th>结果</th></tr></thead>
          <tbody>${rows}</tbody></table></div>`
      : `<div class="muted-box">还没有升级记录。</div>`,
    footer: [close],
  });
  close.onclick = m.close;
}

/* 升级包签名设置：配置发布机的 Ed25519 公钥，可设为「必须是签名包才装」 */
async function openUpgradeSecurity(refresh) {
  let cfg;
  try { cfg = await api("/api/upgrade/security", { silent: true }); }
  catch (e) { toast("签名设置读取失败", "error"); return; }
  const body = `
    <div class="up-result warn">默认只按包里的文件清单核对 SHA-256，任何人都能做出结构合法的包。要确认「包是可信的发布者做的」，就用 Ed25519 签名：
      私钥只放在发布机（<span class="mono">python tools/make_upgrade_key.py</span> 生成），公钥填在这里。
      勾选「强制要求签名」后，没签名或签名不对的包会被直接拒绝。</div>
    <div class="field"><label>升级公钥（PEM）</label>
      <textarea class="input" id="up-pubkey" spellcheck="false"
        style="width:100%;height:170px;resize:vertical;font-family:Consolas,monospace;font-size:11px"
        placeholder="-----BEGIN PUBLIC KEY-----">${esc(cfg.public_key || "")}</textarea></div>
    <label style="display:flex;gap:8px;align-items:center;color:var(--muted);font-size:13px;margin-top:8px">
      <input type="checkbox" id="up-require-sign" ${cfg.require_signature ? "checked" : ""}>强制要求签名升级包</label>
    <div id="up-sec-err"></div>`;
  const cancel = h(`<button class="btn btn-ghost">取消</button>`);
  const save = h(`<button class="btn btn-primary">保存</button>`);
  const m = openModal({ title: "升级包签名设置", wide: true, body, footer: [cancel, save] });
  cancel.onclick = m.close;
  save.onclick = async () => {
    save.disabled = true; save.textContent = "保存中…";
    try {
      await api("/api/upgrade/security", { method: "POST", silent: true, body: {
        public_key: $("#up-pubkey", m.body).value.trim(),
        require_signature: $("#up-require-sign", m.body).checked } });
      toast("签名设置已保存", "success");
      m.close();
      refresh && refresh();
    } catch (e) {
      $("#up-sec-err", m.body).innerHTML = `<div class="up-result err">${esc(e.message)}</div>`;
    }
    save.disabled = false; save.textContent = "保存";
  };
}

/* 版本升级弹窗：选文件 → 上传并读出版本与升级说明 → 询问 → 自动备份 → 最终确认 → 执行 */
function openUpgradeModal(refresh, opts) {
  opts = opts || {};
  const m = openModal({ title: opts.rollback ? "回退上一版本" : "版本升级", wide: true, body: "", footer: [] });
  const B = m.body;
  const foot = h('<div class="modal-foot"></div>');
  m.root.querySelector(".modal").appendChild(foot);
  let locked = false;            // 执行阶段：不允许关掉这个窗口
  /* 拦截挂在 #modal-root 的捕获阶段，一定先于 openModal 自己的遮罩点击处理 */
  const modalRoot = $("#modal-root");
  const onClick = e => {
    if (!document.contains(m.root)) { modalRoot.removeEventListener("click", onClick, true); return; }
    if (locked) e.stopImmediatePropagation();
  };
  const onKey = e => {
    if (!document.contains(m.root)) { document.removeEventListener("keydown", onKey, true); return; }
    if (locked && e.key === "Escape") e.stopImmediatePropagation();
  };
  const onUnload = e => { e.preventDefault(); e.returnValue = ""; };
  modalRoot.addEventListener("click", onClick, true);
  document.addEventListener("keydown", onKey, true);
  m.root.querySelector(".modal-x").onclick = () => { if (!locked) closeModal(); };

  const btn = (text, cls, onclick, disabled) => {
    const b = h(`<button class="btn ${cls}">${esc(text)}</button>`);
    b.onclick = onclick;
    if (disabled) b.disabled = true;
    return b;
  };
  const setFoot = (...bs) => { foot.innerHTML = ""; bs.forEach(b => foot.appendChild(b)); };
  const errBox = msg => {
    const el = $("#up-err", B);
    if (el) el.innerHTML = `<div class="up-result err" style="margin-top:12px">${esc(msg)}</div>`;
  };

  /* ① 选文件 */
  const stepSelect = () => {
    B.innerHTML = `
      <div class="up-drop" id="up-drop">
        <div class="up-drop-ico">⬆</div>
        <div class="up-drop-main">把升级包（zip）拖到这里，或 <button class="link-btn" id="up-pick">选择文件</button></div>
        <div class="muted" style="font-size:12px;margin-top:6px">升级包 = 用 release.bat 生成的版本目录整个压缩成的 zip，或 python tools/make_upgrade.py 生成的 zip（不超过 ${esc(opts.maxUploadMb || 400)}MB）</div>
      </div>
      <input type="file" id="up-file" accept=".zip,application/zip" style="display:none">
      <div id="up-err"></div>`;
    setFoot(btn("关闭", "btn-ghost", () => m.close()));
    const pick = f => { if (f) stepUpload(f); };
    $("#up-pick", B).onclick = e => { e.stopPropagation(); $("#up-file", B).click(); };
    $("#up-drop", B).onclick = () => $("#up-file", B).click();
    $("#up-file", B).onchange = e => {
      const f = e.target.files && e.target.files[0];
      e.target.value = "";
      pick(f);
    };
    const drop = $("#up-drop", B);
    drop.addEventListener("dragover", e => { e.preventDefault(); drop.classList.add("over"); });
    drop.addEventListener("dragleave", () => drop.classList.remove("over"));
    drop.addEventListener("drop", e => {
      e.preventDefault();
      drop.classList.remove("over");
      pick(e.dataTransfer.files && e.dataTransfer.files[0]);
    });
  };

  /* ② 上传（带进度） */
  const stepUpload = file => {
    if (!/\.zip$/i.test(file.name)) { toast("请选择 zip 压缩包", "error"); return; }
    B.innerHTML = `
      <div class="up-progress">
        <div class="up-progress-bar"><i id="up-bar"></i></div>
        <div class="muted" id="up-pct" style="font-size:12px;margin-top:8px">正在上传 ${esc(file.name)}（${upSize(file.size)}）…</div>
      </div>
      <div id="up-err"></div>`;
    setFoot();
    uploadPackage(file, pct => {
      const bar = $("#up-bar", B), txt = $("#up-pct", B);
      if (bar) bar.style.width = pct + "%";
      if (txt) txt.textContent = pct < 100 ? `正在上传 ${pct}%` : "上传完成，正在解压并校验…";
    }).then(stepReview)
      .catch(e => {
        const bar = $("#up-bar", B);
        if (bar) bar.style.width = "0";
        errBox(e.message);
        setFoot(btn("重新选择", "btn-ghost", stepSelect));
      });
  };

  /* ③ 版本、升级说明、数据库预检、签名状态 → 询问是否升级 */
  const stepReview = d => {
    const sig = d.signature || {}, db = d.db || {};
    const sigHtml = sig.status === "verified" ? '<span class="badge ok">Ed25519 签名有效</span>'
      : sig.status === "no_public_key" ? '<span class="badge warn">已签名，但本机没有配置公钥</span>'
      : '<span class="badge warn">未签名</span>';
    const dbHtml = db.ready === undefined ? "" : `
      <div class="up-dbline">
        <span>数据库</span><b>${esc(db.storage === "mysql" ? "MySQL" : "SQLite")}${esc(db.server_version ? " " + db.server_version : "")}${esc(db.database ? " / " + db.database : "")}</b>
        ${db.fallback ? '<span class="badge warn">MySQL 回退 SQLite</span>' : ""}
        ${db.ok ? '<span class="badge ok">升级前检查通过</span>' : '<span class="badge err">检查未通过</span>'}
        ${db.schema_version ? `<span>结构版本 ${esc(db.schema_version)}</span>` : ""}
      </div>
      ${db.warning ? `<div class="up-result err">${esc(db.warning)}</div>` : ""}`;
    const warns = (d.warnings || []).map(w => `<li>${esc(w)}</li>`).join("");
    const ok = (d.newer || d.same) && db.ok !== false;
    B.innerHTML = `
      <div class="up-ver">
        <div class="up-ver-item"><div class="muted" style="font-size:12px">当前版本</div><div class="up-ver-num">v${esc(d.current_version)}</div></div>
        <div class="up-ver-arrow">→</div>
        <div class="up-ver-item"><div class="muted" style="font-size:12px">${d.same ? "升级包版本（与当前相同）" : "升级包版本"}</div><div class="up-ver-num ${ok ? "ok" : "err"}">v${esc(d.version)}</div></div>
        <div class="up-ver-meta muted">
          ${d.summary ? esc(d.summary) + "<br>" : ""}${d.built_at ? `生成时间 ${esc(d.built_at)}<br>` : ""}${d.commit ? `提交 ${esc(d.commit)}<br>` : ""}
          ${d.file_count} 个文件，${upSize(d.total_size)}<br>
          文件校验：${d.verified ? '<span class="badge ok">与发布清单一致</span>' : '<span class="badge warn">没有文件清单，只做了基本检查</span>'}<br>
          签名：${sigHtml}
        </div>
      </div>
      ${dbHtml}
      <div class="up-notes">
        <div class="up-notes-title">升级说明</div>
        ${d.notes && d.notes.length ? `<ul>${d.notes.map(n => `<li>${esc(n)}</li>`).join("")}</ul>` : '<div class="muted">这个发布包没有附带升级说明</div>'}
      </div>
      ${warns ? `<div class="up-result warn"><b>需要注意：</b><ul style="margin:4px 0 0 18px">${warns}</ul></div>` : ""}
      ${d.skipped && d.skipped.length ? `<div class="up-result warn">升级包里带着运行数据（${d.skipped.slice(0, 3).map(esc).join("、")}${d.skipped.length > 3 ? " 等" : ""}），已忽略，不会覆盖本机的数据与配置。</div>` : ""}
      ${!ok ? (d.lower ? '<div class="up-result err">升级包的版本低于当前版本，不能用它升级。</div>'
                       : '<div class="up-result err">这次不能升级：请先处理上面标出的问题。</div>')
            : (d.same ? '<div class="up-result warn">升级包与当前版本相同：将按同版本重新安装（程序文件原样覆盖，数据不动）。要继续吗？下一步会先自动备份当前数据。</div>'
                      : '<div class="up-result warn">确定要从当前版本升级到 v' + esc(d.version) + ' 吗？下一步会先自动备份当前数据。</div>')}
      <div id="up-err"></div>`;
    if (!ok) { setFoot(btn("关闭", "btn-ghost", () => m.close())); return; }
    setFoot(btn("取消", "btn-ghost", () => m.close()),
            btn(d.same ? "是，重新安装（先备份）" : "是，继续（先备份）", "btn-primary", () => stepBackup(d)));
  };

  /* ④ 自动备份 → 最终确认 */
  const stepBackup = async d => {
    B.innerHTML = `<div class="up-line"><span class="up-spin"></span>正在备份当前数据…</div><div id="up-err"></div>`;
    setFoot();
    let r;
    try { r = await api("/api/upgrade/prepare", { method: "POST", body: { id: d.id }, silent: true }); }
    catch (e) {
      B.innerHTML = `<div class="up-result err">备份没有完成：${esc(e.message)}</div>`;
      setFoot(btn("取消", "btn-ghost", () => m.close()),
              btn("重试备份", "btn-primary", () => stepBackup(d)));
      return;
    }
    B.innerHTML = `
      <div class="up-result ok">已自动备份：${esc(r.backup || "（没有生成备份文件）")}
        <div class="muted" style="font-size:12px;margin-top:4px">${esc(r.backup_note || "")}</div></div>
      <div class="up-check">
        <div><b>确认后自动执行：</b></div>
        <ul>
          <li>停止服务</li>
          <li>替换程序文件（数据库、配置、备份、日志原样保留，不需要导出再导入）</li>
          <li>按原来的地址和端口重新启动，整个过程大约 1 分钟</li>
          <li>新版本启动失败时，自动换回当前文件并重新启动</li>
        </ul>
      </div>
      <div class="up-result warn">升级期间请不要关闭或刷新这个页面。确定升级吗？</div>
      <div id="up-err"></div>`;
    setFoot(btn("取消", "btn-ghost", () => m.close()),
            btn((d.same ? "确认重新安装 v" : "确认升级到 v") + d.version, "btn-danger", () => runUpgrade({ path: "/api/upgrade/apply", body: { id: d.id }, id: d.id, noun: "升级" })));
  };

  /* ⑤ 执行：受理后盯着服务停下来、再回来，把结果展示出来 */
  const stepResult = st => {
    if (!st) {
      B.innerHTML = `<div class="up-result err">等了 10 分钟服务还没有恢复。请到服务器上查看 <span class="mono">backend/logs/upgrade.log</span>；服务若没有在运行，双击 <span class="mono">start.bat</span> 启动。</div>`;
      setFoot(btn("重新检测", "btn-primary", async () => {
        if (await probeOnce()) { toast("服务已恢复", "success"); location.reload(); }
        else toast("服务仍未恢复", "error");
      }));
      return;
    }
    const when = st.started_at ? `${esc(st.started_at)} ` : "";
    const bk = st.backup ? `操作前的数据备份：${esc(st.backup)}` : "";
    if (st.stage === "done") {
      const back = !!st.rollback;
      B.innerHTML = `
        <div class="up-result ok">${back ? `已回退到 v${esc(st.to_version)}，服务已重新启动。` : `升级完成：v${esc(st.from_version)} → v${esc(st.to_version)}，新版本已启动。`}
          <div class="muted" style="font-size:12px;margin-top:4px">替换了 ${st.installed || 0} 个文件；${bk}${!back && st.old_dir ? `；上一版本的程序文件保留在 <span class="mono">${esc(st.old_dir)}</span>` : ""}</div>
        </div>
        ${(st.warnings || []).length ? `<div class="up-result warn">${st.warnings.map(esc).join("<br>")}</div>` : ""}
        <div class="muted" style="font-size:12px">页面即将自动刷新…</div>`;
      setFoot(btn("立即刷新", "btn-primary", () => location.reload()));
      toast(back ? `已回退到 v${st.to_version}` : `升级完成，当前版本 v${st.to_version}`, "success");
      setTimeout(() => location.reload(), 2500);
      return;
    }
    if (st.stage === "rolled_back") {
      B.innerHTML = `
        <div class="up-result warn">${esc(st.message || "新版本没有启动成功，已恢复上一版本并重新启动。")}
          <div class="muted" style="font-size:12px;margin-top:4px">${when}数据没有改动；${bk}</div>
          ${st.error ? `<pre>${esc(st.error)}</pre>` : ""}</div>
        <div class="muted" style="font-size:12px;line-height:1.7">常见原因：升级包有问题、依赖装不上、端口被占用。详细过程见服务器上的 backend/logs/upgrade.log，处理后可以重新上传。</div>`;
      setFoot(btn("关闭", "btn-primary", () => { m.close(); refresh(); }));
      return;
    }
    B.innerHTML = `
      <div class="up-result err">${esc(st.message || (st.stage === "unknown" ? "服务已经恢复，但没能确认这次操作的结果。" : "操作没有完成。"))}
        ${st.error ? `<pre>${esc(st.error)}</pre>` : ""}</div>
      <div class="muted" style="font-size:12px;line-height:1.7">详细过程见服务器上的 backend/logs/upgrade.log。</div>`;
    setFoot(btn("刷新页面", "btn-primary", () => location.reload()));
  };

  const runUpgrade = async req => {
    let r;
    try { r = await api(req.path, { method: "POST", body: req.body, silent: true }); }
    catch (e) { errBox(`${req.noun}没有开始：${e.message}`); return; }
    locked = true;
    window.addEventListener("beforeunload", onUnload);
    const t0 = Date.now();
    let down = false;
    const paint = () => {
      B.innerHTML = `<div class="up-running"><span class="up-spin big"></span>
        <div class="up-running-text">${down ? "服务已停止，正在替换文件并重新启动…" : "正在停止服务…"}
          <div class="muted" style="font-size:12px;margin-top:6px">已等待 ${Math.round((Date.now() - t0) / 1000)} 秒。${req.noun}期间请不要关闭或刷新这个页面。</div></div></div>`;
    };
    setFoot();
    paint();
    const timer = setInterval(paint, 1000);
    let st = null;
    try { st = await waitUpgrade(r.id, () => { down = true; paint(); }); }
    catch (e) { st = null; }
    clearInterval(timer);
    locked = false;
    window.removeEventListener("beforeunload", onUnload);
    stepResult(st);
  };

  if (opts.rollback) {
    runUpgrade({ path: "/api/upgrade/rollback", noun: "回退" });
    return;
  }
  stepSelect();
}

async function viewSettings() {
  if (!isAdmin()) { location.hash = "#/app/dashboard"; return; }
  const page = buildShell("settings");
  page.innerHTML = `
    ${pageHead("系统设置", "定时采集、字段、账号、存储、版本升级与系统信息")}
      <div class="card" style="margin-bottom:18px">
        <h3>数据存储方案</h3>
        <div id="store-info" class="muted-box">加载中…</div>
      </div>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:18px" class="settings-grid">
      <div class="card" style="margin-bottom:0">
        <h3>定时采集</h3>
        <div style="display:flex;gap:12px">
          <div class="field" style="flex:1"><label>状态</label>
            <select class="input" id="sch-enabled">
              <option value="1">启用</option>
              <option value="0">停用</option>
            </select></div>
          <div class="field" style="flex:1"><label>间隔（分钟）</label>
            <input class="input num" id="sch-interval" value="30"></div>
          <div class="field" style="flex:1"><label>启动采集</label>
            <select class="input" id="sch-collect-start">
              <option value="1">启用</option>
              <option value="0">停用</option>
            </select></div>
        </div>
        <div class="muted" style="font-size:12px;margin:6px 0 12px;line-height:1.6">启用后按间隔自动采集所有「启用」状态的交换机；采集效果与手动一致（保留历史、离线标红、自动建网段）。保存并启用后会立即执行一轮。「启动采集」开启时服务启动后立即执行一轮（定时采集启用时由其首轮承担，不重复执行）。</div>
        <button class="btn btn-primary" id="sch-save" style="width:100%">保存定时采集设置</button>
      </div>
      <div class="card" style="margin-bottom:0">
        <h3>字段管理</h3>
        <div id="fields-box" class="muted-box">加载中…</div>
        <div style="display:flex;gap:8px;margin-top:12px">
          <input class="input" id="nf-label" placeholder="新字段名称，如 资产编号">
          <button class="btn btn-primary" id="nf-add">添加</button>
        </div>
        <div class="muted" style="font-size:12px;margin-top:8px">字段显示在网格 IP 登记弹窗、悬停详情与 CSV 导出中；停用/删除字段不影响已录入的数据。</div>
      </div>
      <div class="card" style="margin-bottom:0">
        <h3>用户与角色</h3>
        <div id="users-box" class="muted-box">加载中…</div>
        <div class="muted" style="font-size:12px;margin-top:8px">管理员可分配 管理员 / 操作员 / 只读；不能降级最后一个管理员。</div>
      </div>
      <div class="card" style="margin-bottom:0">
        <h3>修改密码</h3>
        <div class="field"><label>当前密码</label><input class="input" id="st-old" type="password"></div>
        <div class="field"><label>新密码</label><input class="input" id="st-new" type="password" placeholder="至少 8 位，需包含字母和数字"></div>
        <div class="field"><label>确认新密码</label><input class="input" id="st-new2" type="password"></div>
        <button class="btn btn-primary" id="st-btn" style="width:100%">修改密码</button>
      </div>
      <div class="card" style="margin-bottom:0">
        <h3>系统信息</h3>
        <div id="sys-info" class="muted-box">加载中…</div>
        <button class="btn btn-ghost" id="audit-btn" style="margin-top:10px">查看操作审计</button>
      </div>
    </div>
    <div class="card" style="margin-top:18px">
      <h3>版本升级</h3>
      <div id="up-info" class="muted-box">加载中…</div>
    </div>
    <div class="card" style="margin-top:18px">
      <h3>备份与恢复</h3>
      <div style="display:flex;gap:12px;flex-wrap:wrap;align-items:flex-end">
        <button class="btn btn-primary" id="bk-export">⬇ 导出备份文件</button>
        <button class="btn btn-ghost" id="bk-restore-btn">⬆ 从备份文件恢复…</button>
        <input type="file" id="bk-file" accept=".zip" style="display:none">
        <div class="field" style="flex:1;min-width:150px"><label>自动备份</label>
          <select class="input" id="bk-enabled">
            <option value="1">启用</option>
            <option value="0">停用</option>
          </select></div>
        <div class="field" style="width:130px"><label>间隔（小时）</label>
          <input class="input num" id="bk-interval" value="24"></div>
        <div class="field" style="width:130px"><label>保留份数</label>
          <input class="input num" id="bk-keep" value="7"></div>
        <button class="btn btn-primary" id="bk-save">保存自动备份设置</button>
      </div>
      <div class="muted" style="font-size:12px;margin:8px 0 0;line-height:1.6">
        备份包含 交换机 / 子网 / ARP 数据 / IP 登记 / 端口备注 / 账号 与加密密钥(zip 包)。
        恢复会<b>覆盖当前全部数据</b>，覆盖前自动保存当前状态快照。自动备份保存到服务器 backend/backups/ 目录。
        <span id="bk-last" style="color:var(--dim)"></span>
      </div>
      <div id="bk-list" style="margin-top:12px"></div>
    </div>`;

  $("#st-btn").onclick = async () => {
    const old_password = $("#st-old").value, new_password = $("#st-new").value, c = $("#st-new2").value;
    if (!old_password || !new_password) { toast("请填写完整", "error"); return; }
    if (new_password !== c) { toast("两次输入的新密码不一致", "error"); return; }
    if (old_password === new_password) { toast("新密码不能与当前密码相同", "error"); return; }
    const btn = $("#st-btn");
    btn.disabled = true; btn.textContent = "提交中…";
    try {
      await api("/api/auth/change-password", { method: "POST", body: { old_password, new_password } });
      toast("密码修改成功", "success");
      $("#st-old").value = $("#st-new").value = $("#st-new2").value = "";
    } catch (e) { /* toast 已弹 */ }
    btn.disabled = false; btn.textContent = "修改密码";
  };

  $("#audit-btn").onclick = async () => {
    let data;
    try { data = await api("/api/audit?size=100", { silent: true }); }
    catch (e) { toast("审计记录读取失败", "error"); return; }
    const items = data.items || [];
    const rows = items.map(x => `<tr>
      <td style="white-space:nowrap;font-size:12px;color:var(--muted)">${esc(fmtDT(x.created_at))}</td>
      <td>${esc(x.username || "—")} <span class="badge neu">${esc(ROLE_TEXT[x.role] || x.role || "—")}</span></td>
      <td class="mono" style="font-size:12px">${esc(x.action || "")}</td>
      <td class="mono" style="font-size:12px">${esc(x.ip || "—")}</td>
      <td>${esc(x.target || "—")}</td>
      <td style="max-width:260px;font-size:12px;color:var(--muted)">${esc(x.detail || "")}</td>
    </tr>`).join("");
    const close = h(`<button class="btn btn-ghost">关闭</button>`);
    const m = openModal({
      title: "操作审计（最近 100 条）", wide: true,
      body: items.length
        ? `<div class="table-wrap"><table class="table">
            <thead><tr><th>时间</th><th>账号</th><th>动作</th><th>来源 IP</th><th>对象</th><th>详情</th></tr></thead>
            <tbody>${rows}</tbody></table></div>`
        : `<div class="muted-box">暂无操作记录。</div>`,
      footer: [close],
    });
    close.onclick = m.close;
  };

  /* 定时采集 */
  $("#sch-save").onclick = async () => {
    const btn = $("#sch-save");
    const body = {
      enabled: $("#sch-enabled").value === "1",
      interval_min: parseInt($("#sch-interval").value, 10) || 30,
      collect_on_start: $("#sch-collect-start").value === "1",
    };
    btn.disabled = true; btn.textContent = "保存中…";
    try {
      await api("/api/setup/scheduler", { method: "POST", body });
      toast(body.enabled ? `定时采集已启用：每 ${body.interval_min} 分钟一轮` : "定时采集已停用", "success");
      toast(body.collect_on_start ? "服务启动后会立即采集一轮" : "服务启动时不再自动采集", body.collect_on_start ? "success" : "info");
    } catch (e) { /* toast 已弹 */ }
    btn.disabled = false; btn.textContent = "保存定时采集设置";
  };

  /* 字段管理 */
  const loadFields = async () => {
    let data;
    try { data = await api("/api/fields"); }
    catch (e) { $("#fields-box").innerHTML = `<div class="muted-box">加载失败</div>`; return; }
    const items = data.items || [];
    $("#fields-box").innerHTML = items.length ? `<div class="table-wrap"><table class="table">
      <thead><tr><th>字段名</th><th>状态</th><th style="width:150px">操作</th></tr></thead>
      <tbody>${items.map(f => `<tr>
        <td><b>${esc(f.label)}</b> <span class="mono" style="font-size:11px;color:var(--dim)">${esc(f.key)}</span></td>
        <td><span class="badge ${f.enabled ? "ok" : "neu"}">${f.enabled ? "启用" : "停用"}</span></td>
        <td style="white-space:nowrap">
          <button class="link-btn fld-edit" data-id="${f.id}">改名</button>
          <button class="link-btn fld-toggle" data-id="${f.id}">${f.enabled ? "停用" : "启用"}</button>
          <button class="link-btn danger fld-del" data-id="${f.id}" data-name="${esc(f.label)}">删除</button>
        </td></tr>`).join("")}</tbody></table></div>`
      : `<div class="muted-box">暂无字段，请在下方添加</div>`;
    $$(".fld-edit").forEach(b => b.onclick = async () => {
      const f = items.find(x => x.id == b.dataset.id);
      const label = await promptDialog(`将字段「${f.label}」改名为：`, f.label);
      if (!label || !label.trim()) return;
      try {
        await api(`/api/fields/${f.id}`, { method: "PUT", body: { label: label.trim() } });
        toast("字段已改名", "success");
        loadFields();
      } catch (e) { /* toast 已弹 */ }
    });
    $$(".fld-toggle").forEach(b => b.onclick = async () => {
      const f = items.find(x => x.id == b.dataset.id);
      try {
        await api(`/api/fields/${f.id}`, { method: "PUT", body: { label: f.label, enabled: !f.enabled } });
        loadFields();
      } catch (e) { /* toast 已弹 */ }
    });
    $$(".fld-del").forEach(b => b.onclick = async () => {
      if (await confirmDialog(`确定删除字段「${b.dataset.name}」？已录入的该字段数据将保留但不再显示。`, { danger: true })) {
        try {
          await api(`/api/fields/${b.dataset.id}`, { method: "DELETE" });
          toast("字段已删除", "success");
          loadFields();
        } catch (e) { /* toast 已弹 */ }
      }
    });
  };
  $("#nf-add").onclick = async () => {
    const label = $("#nf-label").value.trim();
    if (!label) { toast("请填写字段名称", "error"); return; }
    try {
      await api("/api/fields", { method: "POST", body: { label } });
      $("#nf-label").value = "";
      toast("字段已添加", "success");
      loadFields();
    } catch (e) { /* toast 已弹 */ }
  };
  loadFields();

  const loadUsers = async () => {
    let data;
    try { data = await api("/api/users", { silent: true }); }
    catch (e) { $("#users-box").innerHTML = `<div class="muted-box">用户信息加载失败</div>`; return; }
    const roleText = ROLE_TEXT;
    $("#users-box").innerHTML = (data.items || []).length
      ? `<div class="table-wrap"><table class="table">
          <thead><tr><th>账号</th><th>名称</th><th style="width:130px">角色</th></tr></thead>
          <tbody>${(data.items || []).map(u => `<tr>
            <td class="mono">${esc(u.username)}</td>
            <td>${esc(u.display_name || "—")}</td>
            <td><select class="input user-role" data-id="${u.id}">
              ${Object.entries(roleText).map(([k, v]) =>
                `<option value="${k}" ${u.role === k ? "selected" : ""}>${v}</option>`).join("")}
            </select></td>
          </tr>`).join("")}</tbody></table></div>`
      : `<div class="muted-box">暂无用户</div>`;
    $$(".user-role").forEach(sel => sel.onchange = async () => {
      try {
        await api(`/api/users/${sel.dataset.id}/role`, {
          method: "PUT", body: { role: sel.value }});
        toast("角色已更新", "success");
        loadUsers();
      } catch (e) { loadUsers(); }
    });
  };
  loadUsers();

  try {
    const st = await api("/api/setup/status", { silent: true });
    const isMy = st.running_storage === "mysql";
    const storeHtml = st.fallback
      ? `<div class="warn-box">已配置 MySQL 但连接失败，当前自动回退到本地 SQLite 运行<br><span style="font-size:12px">${esc(st.database_error || "")}</span></div>`
      : (isMy
          ? `当前使用 <b>MySQL</b> 存储 <span class="mono" style="font-size:12px">${esc(st.storage.host || "")}:${st.storage.port || 3306} / ${esc(st.storage.database || "")}</span>`
          : `当前使用 <b>本地 SQLite</b> 存储（零配置，数据保存在服务器 data 目录）`);
    const cur = st.running_storage === "mysql" ? "sqlite" : "mysql";
    $("#store-info").innerHTML = `<div style="margin-bottom:12px">${storeHtml}</div>
      <div class="muted" style="font-size:12px;margin-bottom:10px">切换到 MySQL 时可以勾选「同时迁移当前 SQLite 的全部业务数据」；MySQL 连不上时系统会自动回退本地 SQLite 并在界面提示。</div>
      <button class="btn btn-ghost" id="store-switch">切换到${cur === "mysql" ? " MySQL" : " 本地 SQLite"}</button>`;
    $("#store-switch").onclick = () => { location.hash = "#/storage"; };
    const sch = st.scheduler || {};
    $("#sch-enabled").value = sch.enabled ? "1" : "0";
    $("#sch-interval").value = sch.interval_min || 30;
    $("#sch-collect-start").value = (sch.collect_on_start === false) ? "0" : "1";
    const rows = [
      ["系统名称", "Nebula IPAM"],
      ["版本", "v" + esc(st.version || "") + ' <span class="badge ok">运行中</span>'],   // 取服务端报告的版本号：在线升级后这里跟着变
      ["存储方案", st.fallback ? '<span class="badge warn">MySQL 回退中</span>' : (isMy ? '<span class="badge ok">MySQL</span>' : '<span class="badge ok">本地 SQLite</span>')],
      ["数据库", st.database_ready
        ? '<span class="badge ok">已连接</span>'
        : `<span class="badge err">未连接</span> <span style="font-size:12px;color:var(--dim)">${esc(st.database_error || "")}</span>`],
      ["数据库迁移", (st.schema && st.schema.pending && st.schema.pending.length)
        ? `<span class="badge err">待执行 ${st.schema.pending.join(", ")}</span>`
        : `<span class="badge ok">当前 ${esc((st.schema && st.schema.current) || "—")}</span>`],
      ["定时采集", `${sch.enabled ? `<span class="badge ok">每 ${sch.interval_min} 分钟</span>` : '<span class="badge neu">停用</span>'} ${sch.collect_on_start === false ? "" : '<span class="badge ok">启动即采集</span>'}`],
      ["管理员账号", st.admin_exists ? "admin（已创建）" : "—"],
    ];
    $("#sys-info").innerHTML = rows.map(r =>
      `<div class="arp-row" style="padding:7px 0;border-bottom:1px dashed var(--border)">
        <span>${r[0]}</span><b>${r[1]}</b></div>`).join("");
  } catch (e) {
    $("#sys-info").innerHTML = `<div class="muted-box">获取失败</div>`;
    $("#store-info").innerHTML = `<div class="muted-box">获取失败</div>`;
  }

  /* —— 备份与恢复 —— */
  const loadBackup = async () => {
    let cfg, list;
    try { [cfg, list] = await Promise.all([
      api("/api/backup/config", { silent: true }),
      api("/api/backup/list", { silent: true })]); }
    catch (e) { $("#bk-list").innerHTML = `<div class="muted-box">备份信息加载失败</div>`; return; }
    $("#bk-enabled").value = cfg.enabled ? "1" : "0";
    $("#bk-interval").value = cfg.interval_hours || 24;
    $("#bk-keep").value = cfg.keep || 7;
    $("#bk-last").textContent = cfg.last_run
      ? `上次自动备份:${fmtDT(cfg.last_run)}` : "尚未执行过自动备份";
    const rows = (list.items || []).map(f => `<tr>
      <td class="mono" style="font-size:12px">${esc(f.name)}</td>
      <td>${f.kind === "auto" ? '<span class="badge ok">自动</span>'
          : f.kind === "pre-restore" ? '<span class="badge warn">恢复前快照</span>'
          : f.kind === "pre-upgrade" ? '<span class="badge info">升级前备份</span>'
          : '<span class="badge neu">手动</span>'}</td>
      <td class="num">${(f.size / 1024).toFixed(0)} KB</td>
      <td style="color:var(--muted);font-size:12px">${fmtDT(f.created_at)}</td>
      <td style="white-space:nowrap">
        <button class="link-btn bk-dl" data-name="${esc(f.name)}">下载</button>
        ${f.restorable === false
          ? `<span class="badge ${f.mysql_sql ? "ok" : "warn"}"
              title="MySQL 备份需用数据库工具恢复">${f.mysql_sql ? "含 SQL 备份" : "MySQL 工具恢复"}</span>`
          : `<button class="link-btn danger bk-rst" data-name="${esc(f.name)}">恢复</button>`}
        <button class="link-btn danger bk-del" data-name="${esc(f.name)}">删除</button>
      </td></tr>`).join("");
    $("#bk-list").innerHTML = (list.items || []).length
      ? `<div class="table-wrap"><table class="table">
          <thead><tr><th>文件</th><th>类型</th><th style="width:80px">大小</th><th>时间</th><th style="width:130px">操作</th></tr></thead>
          <tbody>${rows}</tbody></table></div>`
      : `<div class="muted-box" style="margin-top:4px">暂无备份文件;点上方「导出备份文件」或启用自动备份</div>`;
    const dlUrl = name => `/api/backup/download/${encodeURIComponent(name)}`;
    $$(".bk-dl").forEach(b => b.onclick = async () => {
      try { await downloadFile(dlUrl(b.dataset.name), b.dataset.name); }
      catch (e) { toast(e.message, "error"); }
    });
    $$(".bk-del").forEach(b => b.onclick = async () => {
      if (await confirmDialog(`确定删除备份 ${b.dataset.name}?`, { danger: true })) {
        try { await api(`/api/backup/${encodeURIComponent(b.dataset.name)}`, { method: "DELETE" }); loadBackup(); }
        catch (e) { /* toast 已弹 */ }
      }
    });
    $$(".bk-rst").forEach(b => b.onclick = () => restoreFromFile(dlUrl(b.dataset.name)));
  };
  const doRestore = async (name, blob) => {
    if (!(await confirmDialog(
      `确定用备份 ${name || "(上传文件)"} 恢复系统?\n当前全部数据(交换机/子网/ARP/登记/备注/账号)将被覆盖,覆盖前会自动保存当前状态快照。`,
      { danger: true, okText: "覆盖恢复" }))) return;
    try {
      const fd = new FormData();
      fd.append("file", blob, name || "backup.zip");
      const res = await fetch("/api/backup/restore", {
        method: "POST", headers: { Authorization: "Bearer " + store.token }, body: fd });
      const data = await res.json();
      if (!res.ok) { toast(data.detail || "恢复失败", "error"); return; }
      toast((data.message || "恢复完成") + ",即将刷新…", "success");
      setTimeout(() => location.reload(), 1600);
    } catch (e) { toast("恢复请求失败:" + e.message, "error"); }
  };
  const restoreFromFile = async url => {
    try {
      const res = await fetch(url, { headers: { Authorization: "Bearer " + store.token } });
      if (!res.ok) { toast("备份文件读取失败", "error"); return; }
      doRestore(url.split("/").pop(), await res.blob());
    } catch (e) { toast("读取失败:" + e.message, "error"); }
  };
  $("#bk-export").onclick = async () => {
    const btn = $("#bk-export");
    btn.disabled = true; btn.textContent = "导出中…";
    try {
      const res = await fetch("/api/backup/export", { headers: { Authorization: "Bearer " + store.token } });
      if (!res.ok) { const d = await res.json(); toast(d.detail || "导出失败", "error"); return; }
      const blob = await res.blob();
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = "ipam-backup-" + new Date().toISOString().slice(0, 10) + ".zip";
      a.click();
      URL.revokeObjectURL(a.href);
      toast("备份已导出", "success");
      loadBackup();
    } catch (e) { toast("导出失败:" + e.message, "error"); }
    btn.disabled = false; btn.textContent = "⬇ 导出备份文件";
  };
  $("#bk-restore-btn").onclick = () => $("#bk-file").click();
  $("#bk-file").onchange = () => {
    const f = $("#bk-file").files && $("#bk-file").files[0];
    if (f) doRestore(f.name, f);
    $("#bk-file").value = "";
  };
  $("#bk-save").onclick = async () => {
    const btn = $("#bk-save");
    const body = {
      enabled: $("#bk-enabled").value === "1",
      interval_hours: parseInt($("#bk-interval").value, 10) || 24,
      keep: parseInt($("#bk-keep").value, 10) || 7,
    };
    btn.disabled = true; btn.textContent = "保存中…";
    try {
      await api("/api/backup/config", { method: "POST", body });
      toast(body.enabled
        ? `自动备份已启用:每 ${body.interval_hours} 小时一次,保留 ${body.keep} 份` : "自动备份已停用", "success");
      loadBackup();
    } catch (e) { /* toast 已弹 */ }
    btn.disabled = false; btn.textContent = "保存自动备份设置";
  };
  /* —— 版本升级 —— */
  const loadUpgrade = async () => {
    const box = $("#up-info");
    let d;
    try { d = await api("/api/upgrade/info", { silent: true }); }
    catch (e) { box.innerHTML = `<div class="muted-box">版本信息加载失败</div>`; return; }
    if (!d.supported) {
      box.innerHTML = `<div class="up-cur">当前版本 <b>v${esc(d.current_version)}</b></div>
        <div class="muted" style="font-size:12px;margin-top:6px">当前环境不支持在线升级：${esc(d.reason)}</div>`;
      return;
    }
    const last = d.last;
    let lastHtml = "";
    if (d.in_progress && last) {
      lastHtml = `<div class="up-last warn">有一个升级正在进行（${esc(last.message || last.stage)}），完成后这里会显示结果</div>`;
    } else if (last && last.stage === "done") {
      lastHtml = `<div class="up-last ok">${last.rollback
        ? `${esc(last.started_at)} 回退到 v${esc(last.to_version)}，成功`
        : `${esc(last.started_at)} 从 v${esc(last.from_version)} 升级到 v${esc(last.to_version)}，成功`}</div>`;
    } else if (last && last.stage === "rolled_back") {
      lastHtml = `<div class="up-last warn">${esc(last.started_at || "")} 升级到 v${esc(last.to_version)} 没有成功，已自动恢复 v${esc(last.from_version)}${last.error ? `（${esc(String(last.error).split("\n")[0])}）` : ""}</div>`;
    } else if (last) {
      lastHtml = `<div class="up-last err">${esc(last.started_at || "")} 的一次升级没有完成：${esc(last.message || "")}</div>`;
    }
    if (last && (last.warnings || []).length) {
      lastHtml += `<div class="up-last warn">${last.warnings.map(esc).join("<br>")}</div>`;
    }
    const db = d.db || {};
    const dbName = (db.storage === "mysql" ? "MySQL" : "SQLite")
      + (db.server_version ? " " + db.server_version : "") + (db.database ? " / " + db.database : "");
    const dbHtml = db.ready === undefined ? "" : `
          <div class="up-db">数据库：<b>${esc(dbName)}</b>
            ${db.fallback ? '<span class="badge warn">MySQL 回退 SQLite</span>' : ""}
            ${db.ok ? '<span class="badge ok">升级前检查正常</span>' : '<span class="badge err">检查异常</span>'}
            ${db.schema_version ? `<span>结构版本 ${esc(db.schema_version)}</span>` : ""}</div>
          ${db.warning ? `<div class="up-last err">${esc(db.warning)}</div>` : ""}`;
    const sec = d.security || {};
    box.innerHTML = `
      <div class="up-top">
        <div>
          <div class="up-cur">当前版本 <b>v${esc(d.current_version)}</b></div>
          ${dbHtml}
          ${lastHtml}
        </div>
        <div class="up-btns">
          ${d.rollback_to && !d.in_progress ? `<button class="btn btn-ghost" id="up-rollback">回退到 v${esc(d.rollback_to)}</button>` : ""}
          <button class="btn btn-ghost" id="up-history">升级记录</button>
          <button class="btn btn-ghost" id="up-security">签名设置${sec.require_signature ? ' <span class="badge ok">强制</span>' : ""}</button>
          <button class="btn btn-primary" id="up-btn"${d.in_progress ? " disabled" : ""}>${d.in_progress ? "升级进行中…" : "⬆ 上传升级包…"}</button>
        </div>
      </div>
      <div class="muted" style="font-size:12px;margin-top:8px;line-height:1.6">升级包是用 release.bat 生成的版本目录压缩成的 zip，或在项目目录运行 <span class="mono">python tools/make_upgrade.py</span> 直接生成。确认后先做数据库预检和自动备份，再替换程序文件并重启服务（约 1 分钟）；数据库与配置保持不变，不需要导出再导入。</div>`;
    if ($("#up-btn")) $("#up-btn").onclick = () => openUpgradeModal(loadUpgrade, { maxUploadMb: d.max_upload_mb });
    if ($("#up-rollback")) $("#up-rollback").onclick = async () => {
      if (await confirmDialog(
        `确定回退到 v${d.rollback_to}？程序会换回上一次升级之前的文件并重新启动服务（约 1 分钟），回退前会自动备份当前数据。如果新版本已经改动了数据库结构，回退后数据可能显示异常，届时请在「备份与恢复」里用升级前的备份恢复。`,
        { title: "回退上一版本", okText: "确认回退" })) {
        openUpgradeModal(loadUpgrade, { rollback: true });
      }
    };
    if ($("#up-history")) $("#up-history").onclick = openUpgradeHistory;
    if ($("#up-security")) $("#up-security").onclick = () => openUpgradeSecurity(loadUpgrade);
  };
  loadUpgrade();
  loadBackup();
}
