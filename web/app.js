/* Linumac web IDE / PWA — vanilla ES module, no runtime build step. */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const state = {
  token: localStorage.getItem("linumac_token") || "",
  ws: null,
  wsConnected: false,
  wsRetry: 1000,
  subscribed: new Set(),
  project: {},
  buildCfg: {},
  uiCfg: {},
  backends: [],
  backendTypes: [],
  devices: [],
  deviceProviders: {},
  builds: [],
  buildsById: {},
  selectedBuildId: null,
  buildLogs: {},
  buildDiagnostics: {},
  selectedPanel: "build",
  tree: [],
  collapsed: new Set(),
  tabs: [],
  activeTab: null,
  terminalSession: null,
  terminalChannel: null,
  terminalBuffer: "",
  deviceLogs: {},
  activeDeviceLog: null,
  activeArtifact: null,
  environment: {},
  fsTimer: null,
};

const SWIFT_KEYWORDS = new Set([
  "import", "struct", "class", "enum", "protocol", "extension", "func", "var", "let", "private",
  "public", "internal", "fileprivate", "open", "static", "final", "override", "init", "deinit",
  "return", "if", "else", "guard", "switch", "case", "default", "for", "while", "repeat", "in",
  "break", "continue", "throw", "throws", "rethrows", "do", "try", "catch", "true", "false", "nil",
  "self", "super", "some", "any", "async", "await", "actor", "typealias", "where", "as", "is",
  "mutating", "nonmutating", "lazy", "weak", "unowned", "required", "convenience", "subscript",
]);

const KEYWORDS_OTHER = new Set([
  "true", "false", "null", "if", "else", "for", "while", "function", "return", "const", "let", "var",
  "import", "export", "class", "def", "from", "async", "await", "try", "catch", "in", "not", "and", "or",
]);

// ---- API / WS ---------------------------------------------------------

class HttpError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

async function api(path, opts = {}) {
  const headers = { ...(opts.headers || {}) };
  if (state.token) headers["Authorization"] = `Bearer ${state.token}`;
  let body = opts.body;
  if (body !== undefined && body !== null && typeof body !== "string" && !(body instanceof Blob)) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(body);
  }
  let resp;
  try {
    resp = await fetch(path, { ...opts, headers, body, credentials: "same-origin" });
  } catch (err) {
    throw new HttpError("Network error — is the daemon running?", 0);
  }
  const ct = resp.headers.get("content-type") || "";
  if (!resp.ok) {
    let msg = resp.statusText || `HTTP ${resp.status}`;
    try {
      if (ct.includes("json")) {
        const data = await resp.json();
        if (data.error) msg = data.error;
      } else {
        const text = await resp.text();
        if (text) msg = text.slice(0, 300);
      }
    } catch (_) { /* ignore */ }
    if (resp.status === 401) showLogin();
    throw new HttpError(msg, resp.status);
  }
  if (ct.includes("application/json")) return resp.json();
  if (ct.includes("text/")) return resp.text();
  return resp;
}

function setConn(status) {
  const el = $("#conn-status");
  el.textContent = status;
  el.className = `status-pill status-${status}`;
}

function connectWS() {
  if (state.ws) {
    try { state.ws.onclose = null; state.ws.close(); } catch (_) { /* ignore */ }
  }
  setConn("connecting");
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const qs = state.token ? `?token=${encodeURIComponent(state.token)}` : "";
  let ws;
  try {
    ws = new WebSocket(`${proto}//${location.host}/ws${qs}`);
  } catch (_) {
    setConn("offline");
    return;
  }
  state.ws = ws;
  ws.onopen = () => {
    state.wsConnected = true;
    state.wsRetry = 1000;
    setConn("online");
    for (const channel of state.subscribed) {
      ws.send(JSON.stringify({ op: "subscribe", channel }));
    }
  };
  ws.onclose = () => {
    state.wsConnected = false;
    setConn("offline");
    if (state.ws === ws) {
      setTimeout(connectWS, state.wsRetry);
      state.wsRetry = Math.min(Math.round(state.wsRetry * 1.7), 10000);
    }
  };
  ws.onerror = () => {};
  ws.onmessage = (ev) => {
    let msg;
    try { msg = JSON.parse(ev.data); } catch (_) { return; }
    handleWsMessage(msg);
  };
}

function wsSend(obj) {
  if (state.ws && state.wsConnected) {
    state.ws.send(JSON.stringify(obj));
    return true;
  }
  return false;
}

function subscribe(channel) {
  if (!channel || state.subscribed.has(channel)) return;
  state.subscribed.add(channel);
  wsSend({ op: "subscribe", channel });
}

function unsubscribe(channel) {
  if (!state.subscribed.has(channel)) return;
  state.subscribed.delete(channel);
  wsSend({ op: "unsubscribe", channel });
}

function handleWsMessage(msg) {
  const channel = msg.channel || "";
  if (channel.startsWith("build.log.")) {
    const bid = channel.slice("build.log.".length);
    const line = msg.line ?? "";
    appendBuildLog(bid, line + "\n");
    return;
  }
  if (channel.startsWith("build.status.")) {
    if (msg.build) updateBuildRecord(msg.build);
    return;
  }
  if (channel.startsWith("build.diagnostics.")) {
    const bid = channel.slice("build.diagnostics.".length);
    state.buildDiagnostics[bid] = msg.diagnostics || [];
    if (bid === state.selectedBuildId) renderBuildDiagnostics();
    return;
  }
  if (channel === "builds") {
    if (msg.build) updateBuildRecord(msg.build);
    return;
  }
  if (channel === "fs.events") {
    clearTimeout(state.fsTimer);
    state.fsTimer = setTimeout(() => { loadTree().catch(() => {}); }, 250);
    return;
  }
  if (channel.startsWith("terminal.")) {
    if (channel !== state.terminalChannel) return;
    if (msg.type === "output") {
      state.terminalBuffer += msg.data || "";
      if (state.terminalBuffer.length > 200000) state.terminalBuffer = state.terminalBuffer.slice(-150000);
      renderTerminal();
    } else if (msg.type === "exit") {
      $("#terminal-status").textContent = "Session ended";
    }
    return;
  }
  if (channel.startsWith("device.logs.")) {
    const udid = channel.slice("device.logs.".length);
    if (msg.type === "log") {
      const prev = state.deviceLogs[udid] || "";
      const next = prev + (msg.line ?? "") + "\n";
      state.deviceLogs[udid] = next.length > 200000 ? next.slice(-150000) : next;
      if (state.activeDeviceLog === udid) renderDeviceLog();
    } else if (msg.type === "error") {
      const prev = state.deviceLogs[udid] || "";
      state.deviceLogs[udid] = prev + `[error] ${msg.error}\n`;
      if (state.activeDeviceLog === udid) renderDeviceLog();
    } else if (msg.type === "exit") {
      const prev = state.deviceLogs[udid] || "";
      state.deviceLogs[udid] = prev + "[stream ended]\n";
      if (state.activeDeviceLog === udid) renderDeviceLog();
    }
  }
}

// ---- Utilities --------------------------------------------------------

function toast(message, isError = false) {
  const el = $("#toast");
  el.textContent = message;
  el.className = `toast${isError ? " error" : ""}`;
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => el.classList.add("hidden"), 3200);
}

function showLogin() {
  $("#login-overlay").classList.remove("hidden");
}

function hideLogin() {
  $("#login-overlay").classList.add("hidden");
  $("#login-error").textContent = "";
}

function escapeHtml(text) {
  return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function formatTime(iso) {
  if (!iso) return "";
  try {
    const d = new Date(iso);
    return d.toLocaleString();
  } catch (_) {
    return iso;
  }
}

function humanSize(n) {
  if (n === null || n === undefined) return "";
  let v = Number(n);
  const units = ["B", "KB", "MB", "GB"];
  for (let i = 0; i < units.length; i++) {
    if (v < 1024 || i === units.length - 1) return i === 0 ? `${v} ${units[i]}` : `${v.toFixed(1)} ${units[i]}`;
    v /= 1024;
  }
  return `${n} B`;
}

function stripAnsi(text) {
  return text
    .replace(/\x1b\][^\x07]*(?:\x07|\x1b\\)/g, "")
    .replace(/\x1b\[[0-?]*[ -/]*[@-~]/g, "")
    .replace(/\r(?!\n)/g, "");
}

// ---- Syntax highlighting ---------------------------------------------

function highlightCode(text, path) {
  if (text.length > 250000) return null;
  const ext = (path.split(".").pop() || "").toLowerCase();
  const isSwift = ext === "swift";
  const isJson = ext === "json";
  const isToml = ext === "toml" || ext === "yml" || ext === "yaml";
  const isHashComment = isToml || ["sh", "py", "rb", "pl"].includes(ext);
  const isMarkdown = ["md", "markdown"].includes(ext);
  if (isMarkdown) {
    return escapeHtml(text)
      .replace(/^(#{1,6} .*)$/gm, '<span class="tok-kw">$1</span>')
      .replace(/`([^`\n]+)`/g, '<span class="tok-str">`$1`</span>');
  }
  const keywords = isSwift ? SWIFT_KEYWORDS : KEYWORDS_OTHER;
  const parts = [];
  let i = 0;
  const n = text.length;
  while (i < n) {
    const ch = text[i];
    const rest = text.slice(i, i + 2);
    if (isSwift && rest === "//" || (isHashComment && ch === "#" && !(isToml && text.slice(i).match(/^#\[/)))) {
      let j = text.indexOf("\n", i);
      if (j === -1) j = n;
      parts.push(`<span class="tok-com">${escapeHtml(text.slice(i, j))}</span>`);
      i = j;
      continue;
    }
    if (isSwift && rest === "/*") {
      let j = text.indexOf("*/", i + 2);
      j = j === -1 ? n : j + 2;
      parts.push(`<span class="tok-com">${escapeHtml(text.slice(i, j))}</span>`);
      i = j;
      continue;
    }
    if (ch === '"' || ch === "'" || (isSwift && ch === "#" && text[i + 1] === '"')) {
      let j = i + 1;
      while (j < n && text[j] !== ch) {
        if (text[j] === "\\") j++;
        if (text[j] === "\n" && ch !== '"') break;
        j++;
      }
      j = Math.min(n, j + 1);
      const raw = text.slice(i, j);
      const isKey = isJson && /^\s*:/.test(text.slice(j, j + 6));
      parts.push(`<span class="${isKey ? "tok-key" : "tok-str"}">${escapeHtml(raw)}</span>`);
      i = j;
      continue;
    }
    if (/[0-9]/.test(ch) && (i === 0 || !/[A-Za-z_]/.test(text[i - 1]))) {
      let j = i + 1;
      while (j < n && /[0-9a-fA-FxX._]/.test(text[j])) j++;
      parts.push(`<span class="tok-num">${escapeHtml(text.slice(i, j))}</span>`);
      i = j;
      continue;
    }
    if (/[A-Za-z_]/.test(ch)) {
      let j = i + 1;
      while (j < n && /[A-Za-z0-9_]/.test(text[j])) j++;
      const word = text.slice(i, j);
      if (keywords.has(word)) {
        parts.push(`<span class="tok-kw">${escapeHtml(word)}</span>`);
      } else if (isToml && /^\s*=/.test(text.slice(j, j + 12))) {
        parts.push(`<span class="tok-key">${escapeHtml(word)}</span>`);
      } else {
        parts.push(escapeHtml(word));
      }
      i = j;
      continue;
    }
    parts.push(escapeHtml(ch));
    i++;
  }
  return parts.join("");
}

// ---- State / panels ---------------------------------------------------

function setView(view) {
  document.body.dataset.view = view;
  for (const btn of $$(".nav-btn")) btn.classList.toggle("active", btn.dataset.view === view);
}

function showPanel(name) {
  state.selectedPanel = name;
  for (const tab of $$(".panel-tab")) tab.classList.toggle("active", tab.dataset.panel === name);
  for (const panel of $$(".panel")) panel.classList.toggle("active", panel.id === `panel-${name}`);
  if (["files", "editor", "build", "devices", "terminal"].includes(name)) {
    setView(name);
  } else {
    setView(name);
  }
  if (name === "git") refreshGit().catch(() => {});
  if (name === "devices") renderDevices();
  if (name === "settings") renderSettings();
}

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme === "light" ? "light" : "dark";
  localStorage.setItem("linumac_theme", theme);
}

// ---- State loading ----------------------------------------------------

async function loadState() {
  const st = await api("/api/state");
  applyState(st);
  return st;
}

function applyState(st) {
  state.project = st.project || {};
  state.projectRoot = st.project_root || "";
  state.buildCfg = st.build || {};
  state.uiCfg = st.ui || {};
  state.backends = st.backends || [];
  state.backendTypes = st.templates ? state.backendTypes : state.backendTypes;
  state.devices = st.devices || [];
  state.deviceProviders = st.device_providers || {};
  state.environment = st.environment || {};
  state.builds = st.builds || [];
  state.buildsById = {};
  for (const b of state.builds) state.buildsById[b.id] = b;

  $("#project-name").textContent = state.project.name || "";
  document.title = state.project.name ? `${state.project.name} — Linumac` : "Linumac";
  const savedTheme = localStorage.getItem("linumac_theme") || state.uiCfg.theme || "dark";
  applyTheme(savedTheme);

  // Build controls
  const backendSel = $("#build-backend");
  backendSel.innerHTML = "";
  for (const b of state.backends) {
    const opt = document.createElement("option");
    opt.value = b.id;
    opt.textContent = `${b.id} (${b.type})${b.capabilities?.reachable ? "" : " — offline"}`;
    backendSel.appendChild(opt);
  }
  if (state.buildCfg.backend && state.backends.some((b) => b.id === state.buildCfg.backend)) {
    backendSel.value = state.buildCfg.backend;
  }
  $("#build-config").value = state.buildCfg.configuration || "Debug";
  if (!$("#build-scheme").value) $("#build-scheme").value = state.project.scheme || state.project.name || "";

  renderSettings();
  renderDevices();
  renderBuildHistory();
  if (state.selectedBuildId && state.buildsById[state.selectedBuildId]) {
    renderBuildPanel();
  }
}

function updateBuildRecord(rec) {
  const idx = state.builds.findIndex((b) => b.id === rec.id);
  if (idx >= 0) state.builds[idx] = rec;
  else state.builds.unshift(rec);
  state.buildsById[rec.id] = rec;
  renderBuildHistory();
  updateArtifactSelect();
  if (rec.id === state.selectedBuildId) renderBuildPanel();
}

// ---- File tree --------------------------------------------------------

async function loadTree() {
  const data = await api("/api/files/tree");
  state.tree = data.entries || [];
  renderTree();
}

function renderTree() {
  const container = $("#file-tree");
  container.innerHTML = "";
  const activePath = state.activeTab;
  let hiddenPrefix = null;
  for (const entry of state.tree) {
    if (hiddenPrefix !== null) {
      if (entry.path.startsWith(hiddenPrefix)) continue;
      hiddenPrefix = null;
    }
    const depth = entry.path.split("/").length - 1;
    const isDir = entry.type === "dir";
    const row = document.createElement("div");
    row.className = `tree-row${entry.path === activePath ? " active" : ""}`;
    row.style.paddingLeft = `${10 + depth * 14}px`;
    row.dataset.path = entry.path;
    const icon = document.createElement("span");
    icon.className = "icon";
    icon.textContent = isDir ? (state.collapsed.has(entry.path) ? "▸" : "▾") : "·";
    const name = document.createElement("span");
    name.className = "name";
    name.textContent = entry.name;
    const del = document.createElement("button");
    del.className = "row-delete";
    del.textContent = "×";
    del.title = `Delete ${entry.name}`;
    del.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      if (!confirm(`Delete ${entry.path}?`)) return;
      try {
        await api("/api/files/delete", { method: "POST", body: { path: entry.path } });
        closeTabsUnder(entry.path);
        await loadTree();
      } catch (err) { toast(err.message, true); }
    });
    row.append(icon, name, del);
    row.addEventListener("click", () => {
      if (isDir) {
        if (state.collapsed.has(entry.path)) state.collapsed.delete(entry.path);
        else state.collapsed.add(entry.path);
        renderTree();
      } else {
        openFile(entry.path).catch((err) => toast(err.message, true));
      }
    });
    container.appendChild(row);
    if (isDir && state.collapsed.has(entry.path)) {
      hiddenPrefix = entry.path + "/";
    }
  }
}

function closeTabsUnder(path) {
  const prefix = path + "/";
  state.tabs = state.tabs.filter((t) => t.path !== path && !t.path.startsWith(prefix));
  if (state.activeTab && !state.tabs.some((t) => t.path === state.activeTab)) {
    state.activeTab = state.tabs.length ? state.tabs[state.tabs.length - 1].path : null;
  }
  renderEditor();
}

async function promptNewPath(kind) {
  const suggestion = kind === "dir" ? "Sources/NewFolder" : "Sources/NewFile.swift";
  const rel = prompt(kind === "dir" ? "New folder path:" : "New file path:", suggestion);
  if (!rel) return;
  try {
    await api("/api/files/create", { method: "POST", body: { path: rel, kind: kind === "dir" ? "dir" : "file" } });
    await loadTree();
    if (kind !== "dir") await openFile(rel);
  } catch (err) { toast(err.message, true); }
}

async function doSearch() {
  const query = $("#search-input").value.trim();
  if (!query) {
    $("#search-results").classList.add("hidden");
    return;
  }
  try {
    const data = await api("/api/files/search", { method: "POST", body: { query } });
    const box = $("#search-results");
    box.innerHTML = "";
    const results = data.results || [];
    if (!results.length) {
      box.innerHTML = '<div class="search-hit muted">No matches</div>';
    }
    for (const hit of results) {
      const el = document.createElement("div");
      el.className = "search-hit";
      el.innerHTML = `<div class="hit-path">${escapeHtml(hit.path)}:${hit.line}</div><div class="hit-line">${escapeHtml(hit.text)}</div>`;
      el.addEventListener("click", () => openFile(hit.path, hit.line).catch((err) => toast(err.message, true)));
      box.appendChild(el);
    }
    box.classList.remove("hidden");
  } catch (err) { toast(err.message, true); }
}

// ---- Editor -----------------------------------------------------------

async function openFile(path, line = null) {
  let tab = state.tabs.find((t) => t.path === path);
  if (!tab) {
    const data = await api(`/api/files/read?path=${encodeURIComponent(path)}`);
    if (data.binary) {
      toast("Binary file cannot be edited", true);
      return;
    }
    tab = { path, content: data.content || "", original: data.content || "" };
    state.tabs.push(tab);
  }
  state.activeTab = path;
  renderTabs();
  renderEditor();
  if (line) jumpToLine(line);
  setView("editor");
}

function renderTabs() {
  const container = $("#editor-tabs");
  container.innerHTML = "";
  for (const tab of state.tabs) {
    const el = document.createElement("div");
    el.className = `editor-tab${tab.path === state.activeTab ? " active" : ""}`;
    const name = tab.path.split("/").pop();
    const label = document.createElement("span");
    label.textContent = name;
    const dirty = document.createElement("span");
    dirty.className = "tab-dot";
    dirty.textContent = tab.content !== tab.original ? "●" : "";
    const close = document.createElement("button");
    close.className = "tab-close";
    close.textContent = "×";
    close.addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (tab.content !== tab.original && !confirm(`Discard unsaved changes in ${name}?`)) return;
      state.tabs = state.tabs.filter((t) => t.path !== tab.path);
      if (state.activeTab === tab.path) {
        state.activeTab = state.tabs.length ? state.tabs[state.tabs.length - 1].path : null;
      }
      renderTabs();
      renderEditor();
      renderTree();
    });
    el.append(label, dirty, close);
    el.addEventListener("click", () => { state.activeTab = tab.path; renderTabs(); renderEditor(); renderTree(); });
    container.appendChild(el);
  }
}

function activeTab() {
  return state.tabs.find((t) => t.path === state.activeTab) || null;
}

function renderEditor() {
  const tab = activeTab();
  const empty = $("#editor-empty");
  const wrap = $("#editor-wrap");
  const pathEl = $("#active-path");
  const dirtyEl = $("#dirty-indicator");
  if (!tab) {
    empty.classList.remove("hidden");
    wrap.classList.add("hidden");
    pathEl.textContent = "No file open";
    dirtyEl.textContent = "";
    return;
  }
  empty.classList.add("hidden");
  wrap.classList.remove("hidden");
  pathEl.textContent = tab.path;
  dirtyEl.textContent = tab.content !== tab.original ? "unsaved" : "";
  const textarea = $("#editor");
  if (textarea.value !== tab.content) textarea.value = tab.content;
  updateHighlight(tab);
  renderTree();
}

function updateHighlight(tab) {
  const textarea = $("#editor");
  const highlight = $("#highlight");
  const numbers = $("#line-numbers");
  const wrap = $("#editor-wrap");
  const html = highlightCode(tab.content, tab.path);
  if (html === null) {
    wrap.classList.add("plain");
  } else {
    wrap.classList.remove("plain");
    highlight.innerHTML = html + "\n";
  }
  const lines = tab.content.split("\n").length;
  numbers.textContent = Array.from({ length: lines }, (_, i) => i + 1).join("\n");
  syncEditorScroll();
}

function syncEditorScroll() {
  const textarea = $("#editor");
  const highlight = $("#highlight");
  const numbers = $("#line-numbers");
  highlight.scrollTop = textarea.scrollTop;
  highlight.scrollLeft = textarea.scrollLeft;
  numbers.scrollTop = textarea.scrollTop;
}

function onEditorInput() {
  const tab = activeTab();
  if (!tab) return;
  tab.content = $("#editor").value;
  $("#dirty-indicator").textContent = tab.content !== tab.original ? "unsaved" : "";
  updateHighlight(tab);
  renderTabs();
}

async function saveActiveFile() {
  const tab = activeTab();
  if (!tab) return;
  try {
    await api("/api/files/write", { method: "PUT", body: { path: tab.path, content: tab.content } });
    tab.original = tab.content;
    renderTabs();
    renderEditor();
    toast(`Saved ${tab.path}`);
    loadTree().catch(() => {});
  } catch (err) { toast(err.message, true); }
}

function insertAtCursor(text) {
  const textarea = $("#editor");
  if (!activeTab()) return;
  const start = textarea.selectionStart;
  const end = textarea.selectionEnd;
  const value = textarea.value;
  textarea.value = value.slice(0, start) + text + value.slice(end);
  textarea.selectionStart = textarea.selectionEnd = start + text.length;
  onEditorInput();
  textarea.focus();
}

function moveCursor(direction) {
  const textarea = $("#editor");
  if (!activeTab()) return;
  const value = textarea.value;
  let pos = textarea.selectionStart;
  if (direction === "left") pos = Math.max(0, pos - 1);
  if (direction === "right") pos = Math.min(value.length, pos + 1);
  if (direction === "up" || direction === "down") {
    const lineStart = value.lastIndexOf("\n", pos - 1) + 1;
    const col = pos - lineStart;
    if (direction === "up") {
      const prevEnd = lineStart - 1;
      if (prevEnd >= 0) {
        const prevStart = value.lastIndexOf("\n", prevEnd - 1) + 1;
        pos = prevStart + Math.min(col, prevEnd - prevStart);
      }
    } else {
      const nextEnd = value.indexOf("\n", pos);
      if (nextEnd !== -1) {
        const nextStart = nextEnd + 1;
        const after = value.indexOf("\n", nextStart);
        const nextLen = (after === -1 ? value.length : after) - nextStart;
        pos = nextStart + Math.min(col, nextLen);
      }
    }
  }
  textarea.selectionStart = textarea.selectionEnd = pos;
  textarea.focus();
}

function jumpToLine(line) {
  const textarea = $("#editor");
  const tab = activeTab();
  if (!tab) return;
  const lines = tab.content.split("\n");
  const target = Math.max(0, Math.min(lines.length - 1, line - 1));
  let offset = 0;
  for (let i = 0; i < target; i++) offset += lines[i].length + 1;
  textarea.focus();
  textarea.setSelectionRange(offset, offset + lines[target].length);
  const lineHeight = 13 * 1.5;
  textarea.scrollTop = Math.max(0, target * lineHeight - textarea.clientHeight / 3);
  syncEditorScroll();
}

// ---- Builds -----------------------------------------------------------

function renderBuildHistory() {
  const container = $("#build-history");
  if (!container) return;
  container.innerHTML = "";
  const builds = [...state.builds].sort((a, b) => String(b.created_at).localeCompare(String(a.created_at)));
  for (const b of builds) {
    const row = document.createElement("div");
    row.className = "build-row";
    row.innerHTML = `
      <span class="badge ${escapeHtml(b.status)}">${escapeHtml(b.status)}</span>
      <span>${escapeHtml(b.scheme || "")} · ${escapeHtml(b.configuration || "")}</span>
      <span class="muted">${escapeHtml(b.backend || "")}</span>
      <span class="muted" style="margin-left:auto">${escapeHtml(formatTime(b.created_at))}</span>
    `;
    row.addEventListener("click", () => selectBuild(b.id));
    container.appendChild(row);
  }
  updateArtifactSelect();
}

async function selectBuild(buildId) {
  state.selectedBuildId = buildId;
  let rec = state.buildsById[buildId];
  if (!rec) {
    try {
      const data = await api(`/api/builds/${encodeURIComponent(buildId)}`);
      rec = data.build;
      state.buildsById[buildId] = rec;
    } catch (err) { toast(err.message, true); return; }
  }
  subscribe(`build.log.${buildId}`);
  subscribe(`build.status.${buildId}`);
  subscribe(`build.diagnostics.${buildId}`);
  if (!(buildId in state.buildLogs)) {
    try {
      const log = await api(`/api/builds/${encodeURIComponent(buildId)}/log`);
      state.buildLogs[buildId] = log || "";
    } catch (_) { state.buildLogs[buildId] = ""; }
  }
  if (rec.diagnostics && !state.buildDiagnostics[buildId]) {
    state.buildDiagnostics[buildId] = rec.diagnostics;
  }
  renderBuildPanel();
  showPanel("build");
}

function appendBuildLog(buildId, text) {
  const prev = state.buildLogs[buildId] || "";
  let next = prev + text;
  if (next.length > 600000) next = next.slice(-450000);
  state.buildLogs[buildId] = next;
  if (buildId === state.selectedBuildId) {
    const logEl = $("#build-log");
    logEl.textContent = next;
    logEl.scrollTop = logEl.scrollHeight;
  }
}

function renderBuildPanel() {
  const bid = state.selectedBuildId;
  const rec = bid ? state.buildsById[bid] : null;
  const statusEl = $("#build-status");
  const logEl = $("#build-log");
  const cancelBtn = $("#btn-cancel-build");
  const artifactEl = $("#build-artifact");
  if (!rec) {
    statusEl.textContent = "Idle";
    statusEl.className = "build-status muted";
    logEl.textContent = "";
    cancelBtn.classList.add("hidden");
    artifactEl.classList.add("hidden");
    renderBuildDiagnostics();
    return;
  }
  const running = rec.status === "running" || rec.status === "queued";
  statusEl.textContent = `${rec.status} — ${rec.id}${rec.error ? " — " + rec.error : ""}`;
  statusEl.className = `build-status ${rec.status}`;
  cancelBtn.classList.toggle("hidden", !running);
  logEl.textContent = state.buildLogs[bid] || "";
  logEl.scrollTop = logEl.scrollHeight;
  renderBuildDiagnostics();
  if (rec.status === "success" && rec.artifact_name) {
    artifactEl.classList.remove("hidden");
    artifactEl.innerHTML = `
      <div><strong>${escapeHtml(rec.artifact_name)}</strong> · ${humanSize(rec.artifact_size)}</div>
      <div class="muted">sha256: ${escapeHtml((rec.sha256 || "").slice(0, 24))}…</div>
      <div class="row gap wrap">
        <button class="small-btn" id="btn-download-artifact">Download</button>
        <button class="small-btn" id="btn-export-artifact">Export QR</button>
        <button class="small-btn" id="btn-install-artifact">Install on device…</button>
      </div>
    `;
    $("#btn-download-artifact").addEventListener("click", () => downloadArtifact(rec.id));
    $("#btn-export-artifact").addEventListener("click", () => showExport(rec.id).catch((err) => toast(err.message, true)));
    $("#btn-install-artifact").addEventListener("click", () => {
      state.activeArtifact = rec.id;
      updateArtifactSelect();
      showPanel("devices");
    });
  } else {
    artifactEl.classList.add("hidden");
  }
}

function renderBuildDiagnostics() {
  const box = $("#build-diagnostics");
  if (!box) return;
  const bid = state.selectedBuildId;
  const diags = (bid && state.buildDiagnostics[bid]) || [];
  box.innerHTML = "";
  for (const d of diags) {
    const el = document.createElement("div");
    el.className = `diag-item diag-${d.severity === "error" ? "error" : "warning"}`;
    el.textContent = `${d.path}:${d.line}${d.column ? ":" + d.column : ""} ${d.severity}: ${d.message}`;
    el.addEventListener("click", () => openDiagnostic(d).catch((err) => toast(err.message, true)));
    box.appendChild(el);
  }
}

async function openDiagnostic(diag) {
  let rel = diag.path;
  const projectRoot = state.projectRoot || null;
  if (projectRoot && rel.startsWith(projectRoot + "/")) rel = rel.slice(projectRoot.length + 1);
  if (!state.tree.some((e) => e.path === rel)) {
    const matches = state.tree.filter((e) => e.type !== "dir" && (diag.path.endsWith("/" + e.path) || diag.path === e.path));
    if (matches.length) {
      matches.sort((a, b) => b.path.length - a.path.length);
      rel = matches[0].path;
    } else {
      const idx = diag.path.indexOf("/Sources/");
      const idx2 = diag.path.indexOf("/Tests/");
      if (idx >= 0) rel = diag.path.slice(idx + 1);
      else if (idx2 >= 0) rel = diag.path.slice(idx2 + 1);
    }
  }
  await openFile(rel, diag.line);
}

async function startBuild() {
  const backend = $("#build-backend").value;
  const configuration = $("#build-config").value;
  const scheme = $("#build-scheme").value.trim();
  try {
    const data = await api("/api/builds", { method: "POST", body: { backend, configuration, scheme } });
    const rec = data.build;
    state.builds.unshift(rec);
    state.buildsById[rec.id] = rec;
    state.buildLogs[rec.id] = "";
    state.buildDiagnostics[rec.id] = [];
    await selectBuild(rec.id);
    renderBuildHistory();
    toast(`Build ${rec.id} started`);
  } catch (err) { toast(err.message, true); }
}

async function cancelBuild() {
  if (!state.selectedBuildId) return;
  try {
    await api(`/api/builds/${encodeURIComponent(state.selectedBuildId)}/cancel`, { method: "POST" });
    toast("Cancel requested");
  } catch (err) { toast(err.message, true); }
}

async function downloadArtifact(buildId) {
  try {
    const headers = {};
    if (state.token) headers["Authorization"] = `Bearer ${state.token}`;
    const resp = await fetch(`/api/builds/${encodeURIComponent(buildId)}/artifact`, { headers, credentials: "same-origin" });
    if (!resp.ok) throw new Error(`Download failed (${resp.status})`);
    const blob = await resp.blob();
    const rec = state.buildsById[buildId];
    const name = rec?.artifact_name || "artifact.ipa";
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  } catch (err) { toast(err.message, true); }
}

function updateArtifactSelect() {
  const sel = $("#device-artifact");
  if (!sel) return;
  const prev = sel.value || state.activeArtifact || "";
  sel.innerHTML = "";
  const ready = state.builds.filter((b) => b.status === "success" && b.artifact_name);
  for (const b of ready) {
    const opt = document.createElement("option");
    opt.value = b.id;
    opt.textContent = `${b.artifact_name} (${b.scheme}, ${b.id})`;
    sel.appendChild(opt);
  }
  if (prev && ready.some((b) => b.id === prev)) sel.value = prev;
  else if (ready.length) sel.value = ready[0].id;
  state.activeArtifact = sel.value || null;
}

async function showExport(buildId) {
  const data = await api(`/api/export/${encodeURIComponent(buildId)}`);
  $("#qr-image").innerHTML = data.qr_svg;
  $("#qr-url").textContent = data.url;
  $("#qr-dialog").dataset.url = data.url;
  const dialog = $("#qr-dialog");
  if (typeof dialog.showModal === "function") dialog.showModal();
  else dialog.setAttribute("open", "");
}

// ---- Devices ----------------------------------------------------------

function renderDevices() {
  const providersEl = $("#device-providers");
  providersEl.innerHTML = "";
  for (const [pid, caps] of Object.entries(state.deviceProviders || {})) {
    const div = document.createElement("div");
    div.textContent = `${caps.available ? "✅" : "❌"} ${pid}${caps.experimental ? " (experimental)" : ""} — ${caps.notes || ""}`;
    providersEl.appendChild(div);
  }
  const listEl = $("#device-list");
  listEl.innerHTML = "";
  if (!state.devices.length) {
    const empty = document.createElement("div");
    empty.className = "muted";
    empty.textContent = "No devices connected. On a phone, export an IPA and sideload; on Linux PC connect via USB with usbmuxd.";
    listEl.appendChild(empty);
  }
  for (const d of state.devices) {
    const card = document.createElement("div");
    card.className = "device-card";
    card.innerHTML = `
      <div class="device-name">${escapeHtml(d.name || "Device")}</div>
      <div class="device-meta">${escapeHtml(d.model || "")} · iOS ${escapeHtml(d.ios_version || "?")} · ${escapeHtml(d.provider || "")} · ${escapeHtml(d.connection || "")}</div>
      <div class="device-meta">${escapeHtml(d.udid || "")}</div>
      <div class="row gap wrap">
        <button class="small-btn" data-act="install">Install</button>
        <button class="small-btn" data-act="launch">Launch</button>
        <button class="small-btn" data-act="pair">Pair</button>
        <button class="small-btn" data-act="logs">Stream logs</button>
        <button class="small-btn" data-act="crashes">Crashes</button>
      </div>
    `;
    card.querySelector('[data-act="install"]').addEventListener("click", () => deviceAction(d.udid, "install"));
    card.querySelector('[data-act="launch"]').addEventListener("click", () => deviceAction(d.udid, "launch"));
    card.querySelector('[data-act="pair"]').addEventListener("click", () => deviceAction(d.udid, "pair"));
    card.querySelector('[data-act="logs"]').addEventListener("click", () => startDeviceLogs(d.udid));
    card.querySelector('[data-act="crashes"]').addEventListener("click", () => loadCrashes(d.udid));
    listEl.appendChild(card);
  }
  updateArtifactSelect();
  renderDeviceLog();
}

function renderDeviceLog() {
  const el = $("#device-log");
  if (!el) return;
  const udid = state.activeDeviceLog;
  el.textContent = udid ? (state.deviceLogs[udid] || "") : "";
  el.scrollTop = el.scrollHeight;
}

async function deviceAction(udid, action) {
  state.activeDeviceLog = udid;
  subscribe(`device.logs.${udid}`);
  try {
    if (action === "install") {
      const artifactId = $("#device-artifact").value;
      if (!artifactId) throw new Error("Build an artifact first");
      toast("Installing…");
      await api(`/api/devices/${encodeURIComponent(udid)}/install`, { method: "POST", body: { artifact_id: artifactId } });
      toast("Installed");
    } else if (action === "launch") {
      await api(`/api/devices/${encodeURIComponent(udid)}/launch`, { method: "POST", body: { bundle_id: state.project.bundle_id } });
      toast("Launch requested");
    } else if (action === "pair") {
      await api(`/api/devices/${encodeURIComponent(udid)}/pair`, { method: "POST", body: {} });
      toast("Pair requested");
    }
    renderDeviceLog();
  } catch (err) {
    toast(err.message, true);
    state.deviceLogs[udid] = (state.deviceLogs[udid] || "") + `[error] ${err.message}\n`;
    renderDeviceLog();
  }
}

async function startDeviceLogs(udid) {
  state.activeDeviceLog = udid;
  subscribe(`device.logs.${udid}`);
  try {
    await api(`/api/devices/${encodeURIComponent(udid)}/logs/start`, { method: "POST", body: {} });
    renderDeviceLog();
  } catch (err) { toast(err.message, true); }
}

async function loadCrashes(udid) {
  state.activeDeviceLog = udid;
  try {
    const data = await api(`/api/devices/${encodeURIComponent(udid)}/crashes`);
    state.deviceLogs[udid] = (data.crashes || []).join("\n") || "No crash reports";
    renderDeviceLog();
  } catch (err) { toast(err.message, true); }
}

// ---- Terminal ---------------------------------------------------------

function renderTerminal() {
  const el = $("#terminal-output");
  if (!el) return;
  el.textContent = stripAnsi(state.terminalBuffer);
  el.scrollTop = el.scrollHeight;
}

async function newTerminal() {
  try {
    const info = await api("/api/terminal/sessions", { method: "POST", body: { rows: 24, cols: 80 } });
    if (state.terminalChannel) unsubscribe(state.terminalChannel);
    state.terminalSession = info.session_id;
    state.terminalChannel = info.channel;
    state.terminalBuffer = "";
    subscribe(info.channel);
    $("#terminal-status").textContent = `Session ${info.session_id} (${info.mode})`;
    renderTerminal();
    $("#terminal-input").focus();
  } catch (err) { toast(err.message, true); }
}

function sendTerminal(data) {
  if (!state.terminalChannel) return;
  wsSend({ op: "input", channel: state.terminalChannel, data });
}

// ---- Git --------------------------------------------------------------

async function refreshGit() {
  try {
    const status = await api("/api/git/status");
    const branchEl = $("#git-branch");
    const changesEl = $("#git-changes");
    changesEl.innerHTML = "";
    if (!status.is_repo) {
      branchEl.textContent = "Not a git repository";
      $("#git-diff").textContent = "";
      return;
    }
    branchEl.textContent = `Branch: ${status.branch || "(detached)"}`;
    for (const change of status.changes || []) {
      const el = document.createElement("div");
      el.className = "git-change";
      el.textContent = `${change.status} ${change.path}`;
      el.addEventListener("click", async () => {
        try {
          const diff = await api(`/api/git/diff?path=${encodeURIComponent(change.path)}`);
          $("#git-diff").textContent = diff.diff || "(no diff)";
        } catch (err) { toast(err.message, true); }
      });
      changesEl.appendChild(el);
    }
    if (!(status.changes || []).length) {
      const diff = await api("/api/git/diff");
      $("#git-diff").textContent = diff.diff || "(clean)";
    }
  } catch (err) {
    $("#git-branch").textContent = err.message;
  }
}

async function gitAction(action) {
  try {
    if (action === "commit") {
      const message = $("#git-commit-msg").value.trim();
      if (!message) throw new Error("Commit message required");
      await api("/api/git/commit", { method: "POST", body: { message } });
      $("#git-commit-msg").value = "";
    } else if (action === "branch") {
      const name = $("#git-branch-name").value.trim();
      if (!name) throw new Error("Branch name required");
      await api("/api/git/branch", { method: "POST", body: { name, create: false } });
    } else if (action === "branch-create") {
      const name = $("#git-branch-name").value.trim();
      if (!name) throw new Error("Branch name required");
      await api("/api/git/branch", { method: "POST", body: { name, create: true } });
    } else {
      await api(`/api/git/${action}`, { method: "POST", body: {} });
    }
    await refreshGit();
    toast("Git updated");
  } catch (err) { toast(err.message, true); }
}

// ---- Settings ---------------------------------------------------------

function renderSettings() {
  const p = state.project || {};
  const b = state.buildCfg || {};
  const set = (id, val) => { const el = $(id); if (el && document.activeElement !== el) el.value = val ?? ""; };
  set("#cfg-name", p.name);
  set("#cfg-bundle", p.bundle_id);
  set("#cfg-scheme", p.scheme);
  set("#cfg-deploy", p.deployment_target);
  set("#cfg-config", b.configuration || "Debug");
  set("#cfg-prune", b.prune_keep ?? 10);
  const sel = $("#cfg-backend");
  sel.innerHTML = '<option value="">(none)</option>';
  for (const backend of state.backends || []) {
    const opt = document.createElement("option");
    opt.value = backend.id;
    opt.textContent = `${backend.id} (${backend.type})`;
    sel.appendChild(opt);
  }
  sel.value = b.backend || "";

  const list = $("#backend-list");
  list.innerHTML = "";
  for (const backend of state.backends || []) {
    const card = document.createElement("div");
    card.className = "backend-card";
    const caps = backend.capabilities || {};
    const capText = [
      `${caps.reachable ? "✅ reachable" : "❌ unreachable"}${caps.experimental ? " [experimental]" : ""}`,
      caps.notes || "",
      (caps.tools || []).length ? `tools: ${(caps.tools || []).join(", ")}` : "",
    ].filter(Boolean).join("\n");
    card.innerHTML = `
      <div class="row between">
        <strong>${escapeHtml(backend.id)}</strong>
        <span class="muted">${escapeHtml(backend.type)}${backend.is_default ? " · default" : ""}</span>
      </div>
      <div class="caps">${escapeHtml(capText)}</div>
      <div class="row gap wrap">
        <button class="small-btn" data-act="test">Test</button>
        ${backend.type === "github-actions" ? '<button class="small-btn" data-act="workflow">Generate workflow</button>' : ""}
        <button class="small-btn" data-act="delete">Delete</button>
      </div>
    `;
    card.querySelector('[data-act="test"]').addEventListener("click", async () => {
      try {
        const data = await api(`/api/backends/${encodeURIComponent(backend.id)}/test`, { method: "POST", body: {} });
        toast(`${backend.id}: ${data.capabilities.reachable ? "reachable" : "unreachable"} — ${data.capabilities.notes || ""}`);
        await loadState();
      } catch (err) { toast(err.message, true); }
    });
    card.querySelector('[data-act="delete"]').addEventListener("click", async () => {
      if (!confirm(`Remove backend ${backend.id}?`)) return;
      try {
        await api(`/api/backends/${encodeURIComponent(backend.id)}`, { method: "DELETE" });
        await loadState();
      } catch (err) { toast(err.message, true); }
    });
    const wfBtn = card.querySelector('[data-act="workflow"]');
    if (wfBtn) {
      wfBtn.addEventListener("click", async () => {
        try {
          const data = await api(`/api/backends/${encodeURIComponent(backend.id)}/workflow`, { method: "POST", body: {} });
          toast(`Wrote ${data.path}`);
          await loadTree();
        } catch (err) { toast(err.message, true); }
      });
    }
    list.appendChild(card);
  }

  const env = state.environment || {};
  $("#doctor-info").textContent = [
    `Platform: ${env.platform || "?"} (${env.arch || "?"})`,
    `Runtime: ${env.is_termux ? "Termux " : ""}${env.is_proot ? "proot " : ""}${env.is_android ? "Android" : "Linux/Unix"}`,
    `Watcher: ${state.environment ? (env.inotify_expected ? "inotify" : "polling") : "?"}`,
    `RAM free: ${env.mem_available_mb || "?"}/${env.mem_total_mb || "?"} MB`,
    `Disk free: ${env.disk_free_mb || "?"} MB`,
  ].join("\n");
}

async function saveConfig() {
  try {
    const payload = {
      project: {
        name: $("#cfg-name").value.trim(),
        bundle_id: $("#cfg-bundle").value.trim(),
        scheme: $("#cfg-scheme").value.trim(),
        deployment_target: $("#cfg-deploy").value.trim(),
      },
      build: {
        backend: $("#cfg-backend").value,
        configuration: $("#cfg-config").value,
        prune_keep: Number($("#cfg-prune").value) || 10,
      },
    };
    await api("/api/config", { method: "PUT", body: payload });
    await loadState();
    toast("Settings saved");
  } catch (err) { toast(err.message, true); }
}

async function addBackend() {
  const id = $("#backend-id").value.trim();
  const type = $("#backend-type").value;
  if (!id) { toast("Backend ID required", true); return; }
  const options = {};
  const add = (key, selector) => {
    const val = $(selector).value.trim();
    if (val) options[key] = val;
  };
  if (type === "ssh-mac") {
    add("host", "#backend-host");
    add("user", "#backend-user");
    add("identity", "#backend-identity");
    add("team_id", "#backend-team");
  } else if (type === "github-actions") {
    add("repo", "#backend-repo");
    add("workflow", "#backend-workflow");
  } else if (type === "local-cross") {
    add("sdk_path", "#backend-sdk");
  }
  try {
    await api("/api/backends", { method: "POST", body: { id, type, ...options } });
    await loadState();
    toast(`Backend ${id} saved`);
  } catch (err) { toast(err.message, true); }
}

// ---- Event wiring / boot ---------------------------------------------

function bindEvents() {
  $("#login-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    state.token = $("#login-token").value.trim();
    if (!state.token) return;
    localStorage.setItem("linumac_token", state.token);
    try {
      await api("/api/state");
      hideLogin();
      connectWS();
      await initAfterAuth();
    } catch (err) {
      $("#login-error").textContent = err.message;
      state.token = "";
      localStorage.removeItem("linumac_token");
    }
  });

  for (const btn of $$(".nav-btn")) {
    btn.addEventListener("click", () => {
      const view = btn.dataset.view;
      if (view === "files") { setView("files"); loadTree().catch(() => {}); }
      else if (view === "editor") setView("editor");
      else showPanel(view);
    });
  }
  for (const tab of $$(".panel-tab")) {
    tab.addEventListener("click", () => showPanel(tab.dataset.panel));
  }
  $("#btn-git").addEventListener("click", () => showPanel("git"));
  $("#btn-settings").addEventListener("click", () => showPanel("settings"));
  $("#btn-theme").addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    applyTheme(next);
    api("/api/config", { method: "PUT", body: { ui: { theme: next } } }).catch(() => {});
  });

  $("#btn-new-file").addEventListener("click", () => promptNewPath("file"));
  $("#btn-new-folder").addEventListener("click", () => promptNewPath("dir"));
  $("#btn-refresh-files").addEventListener("click", () => loadTree().catch((err) => toast(err.message, true)));
  $("#btn-search").addEventListener("click", doSearch);
  $("#search-input").addEventListener("keydown", (ev) => { if (ev.key === "Enter") doSearch(); });

  const editor = $("#editor");
  editor.addEventListener("input", onEditorInput);
  editor.addEventListener("scroll", syncEditorScroll);
  editor.addEventListener("keydown", (ev) => {
    if (ev.key === "Tab") {
      ev.preventDefault();
      insertAtCursor("  ");
    } else if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "s") {
      ev.preventDefault();
      saveActiveFile();
    }
  });
  $("#btn-save").addEventListener("click", saveActiveFile);
  for (const btn of $$("#touch-keys button")) {
    btn.addEventListener("click", () => {
      if (btn.dataset.arrow) moveCursor(btn.dataset.arrow);
      else insertAtCursor(btn.dataset.insert || "");
    });
  }

  $("#btn-build").addEventListener("click", startBuild);
  $("#btn-cancel-build").addEventListener("click", cancelBuild);

  $("#btn-refresh-devices").addEventListener("click", async () => {
    try {
      const data = await api("/api/devices?refresh=1");
      state.devices = data.devices || [];
      state.deviceProviders = data.providers || {};
      renderDevices();
    } catch (err) { toast(err.message, true); }
  });
  $("#device-artifact").addEventListener("change", (ev) => { state.activeArtifact = ev.target.value; });

  $("#btn-new-terminal").addEventListener("click", newTerminal);
  $("#terminal-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    if (!state.terminalChannel) { toast("Start a terminal first", true); return; }
    const input = $("#terminal-input");
    sendTerminal(input.value + "\n");
    input.value = "";
  });
  window.addEventListener("resize", () => {
    if (state.terminalChannel && state.wsConnected) {
      const cols = Math.max(40, Math.floor(($("#terminal-output").clientWidth || 600) / 7));
      wsSend({ op: "resize", channel: state.terminalChannel, rows: 24, cols });
    }
  });

  $("#btn-git-refresh").addEventListener("click", () => refreshGit().catch(() => {}));
  $("#btn-git-commit").addEventListener("click", () => gitAction("commit"));
  $("#btn-git-branch").addEventListener("click", () => gitAction("branch"));
  $("#btn-git-branch-create").addEventListener("click", () => gitAction("branch-create"));
  $("#btn-git-pull").addEventListener("click", () => gitAction("pull"));
  $("#btn-git-push").addEventListener("click", () => gitAction("push"));

  $("#btn-save-config").addEventListener("click", saveConfig);
  $("#btn-add-backend").addEventListener("click", addBackend);

  $("#btn-close-qr").addEventListener("click", () => { const d = $("#qr-dialog"); if (d.close) d.close(); else d.removeAttribute("open"); });
  $("#btn-copy-url").addEventListener("click", async () => {
    const url = $("#qr-dialog").dataset.url || "";
    try {
      await navigator.clipboard.writeText(url);
      toast("URL copied");
    } catch (_) {
      prompt("Copy URL:", url);
    }
  });
}

async function initAfterAuth() {
  await loadState();
  subscribe("builds");
  subscribe("fs.events");
  await loadTree();
  const preferred = state.buildCfg.backend || (state.backends[0] && state.backends[0].id);
  if (preferred) $("#build-backend").value = preferred;
  if (state.builds.length) {
    const latest = [...state.builds].sort((a, b) => String(b.created_at).localeCompare(String(a.created_at)))[0];
    await selectBuild(latest.id);
    if (document.body.dataset.view !== "build") setView("files");
  }
}

async function boot() {
  bindEvents();
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
  // Try without explicit token first (cookie session from tokenized URL).
  try {
    const st = await api("/api/state");
    applyState(st);
    connectWS();
    await initAfterAuth();
  } catch (err) {
    if (err.status === 401) {
      showLogin();
    } else {
      toast(err.message, true);
    }
  }
}

boot();
