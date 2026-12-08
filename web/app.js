/* ChainLens 控制台：无构建依赖的原生 JS，负责登录、SSE 问答、图谱与账本渲染。 */

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

const NODE_LABELS = {
  planner: "Planner · 查询规划",
  graph_scout: "GraphScout · 图谱检索",
  doc_scout: "DocScout · 文档召回",
  analyst: "Analyst · 证据分析",
  critic: "Critic · 事实核查",
  writer: "Writer · 报告撰写",
};

const VIEW_META = {
  ask: ["智能问答", "Planner → GraphScout / DocScout → Analyst → Critic → Writer"],
  graph: ["图谱探索", "实体链接 + 多跳子图，直接查看产业链关系"],
  history: ["运行历史", "每次问答的耗时、Token、成本与反馈"],
  usage: ["用量账本", "按日聚合的调用量与成本，用于容量与预算评估"],
  eval: ["评测趋势", "golden set 指标随版本的变化，以及与行业基线的对比"],
  knowledge: ["知识库", "文档 / 图谱 / 向量一致性状态，以及增量同步与全量重建任务"],
};

const PALETTE = ["#5b8cff", "#22c3a6", "#f5a524", "#f06b9a", "#a78bfa", "#38bdf8", "#f97316", "#84cc16"];

const store = {
  token: localStorage.getItem("cl_token") || "",
  refresh: localStorage.getItem("cl_refresh") || "",
  user: null,
  meta: null,
  industry: localStorage.getItem("cl_industry") || "",
  currentRunId: null,
  historyRunId: null,
  historyConversationId: null,
  conversationId: null,
  conversationTitle: "",
  conversationMessages: [],
  conversationSummary: "",
  conversations: [],
  runsOffset: 0,
  runsTotal: 0,
  evalPoints: [],
  evalMetric: "correctness",
  evalDetailId: null,
  knowledge: null,
  knowledgeJobs: [],
  knowledgeBusy: false,
  streaming: false,
};

/* ---------------- 基础工具 ---------------- */

function toast(message, isError = false) {
  const el = $("#toast");
  el.textContent = message;
  el.classList.toggle("error", isError);
  el.classList.add("show");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => el.classList.remove("show"), 3200);
}

function escapeHtml(value) {
  return String(value).replace(
    /[&<>"']/g,
    (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char],
  );
}

function truncate(text, limit = 120) {
  const value = String(text || "").replace(/\s+/g, " ").trim();
  return value.length > limit ? value.slice(0, limit) + "…" : value;
}

function formatNumber(value) {
  return Number(value || 0).toLocaleString("zh-CN");
}

function formatCost(value) {
  const cost = Number(value || 0);
  if (!cost) return "$0";
  return cost < 0.01 ? `$${cost.toFixed(6)}` : `$${cost.toFixed(4)}`;
}

function formatTime(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("zh-CN", { hour12: false });
}

function newThreadId() {
  if (window.crypto && crypto.randomUUID) return crypto.randomUUID().replace(/-/g, "").slice(0, 12);
  return Math.random().toString(16).slice(2, 14);
}

/* ---------------- 认证 ---------------- */

function setTokens(data) {
  store.token = data.access_token || "";
  store.refresh = data.refresh_token || "";
  localStorage.setItem("cl_token", store.token);
  localStorage.setItem("cl_refresh", store.refresh);
}

function clearTokens() {
  store.token = "";
  store.refresh = "";
  store.user = null;
  localStorage.removeItem("cl_token");
  localStorage.removeItem("cl_refresh");
}

async function refreshToken() {
  if (!store.refresh) return false;
  try {
    const res = await fetch("/api/auth/refresh", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: store.refresh }),
    });
    if (!res.ok) return false;
    setTokens(await res.json());
    return true;
  } catch {
    return false;
  }
}

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (store.token) headers.Authorization = `Bearer ${store.token}`;
  if (store.industry) headers["X-Industry"] = store.industry;
  if (options.body && !headers["Content-Type"]) headers["Content-Type"] = "application/json";

  let response = await fetch(path, { ...options, headers });
  if (response.status === 401 && (await refreshToken())) {
    headers.Authorization = `Bearer ${store.token}`;
    response = await fetch(path, { ...options, headers });
  }
  if (!response.ok) {
    throw new Error(await responseError(response));
  }
  return response;
}

async function responseError(response) {
  try {
    const body = await response.json();
    if (typeof body.detail === "string") return body.detail;
    if (Array.isArray(body.detail)) return body.detail.map((item) => item.msg || "参数错误").join("；");
  } catch {
    /* ignore */
  }
  return `请求失败（${response.status}）`;
}

function showLogin() {
  $("#shell").classList.add("hidden");
  $("#login").classList.remove("hidden");
  $("#login-error").textContent = "";
}

function showShell() {
  $("#login").classList.add("hidden");
  $("#shell").classList.remove("hidden");
}

function applyPermissions() {
  const permissions = new Set(store.user?.permissions || []);
  const canEval = Boolean(store.user?.is_superuser) || permissions.has("eval:view");
  const nav = document.querySelector('.nav-item[data-view="eval"]');
  if (nav) nav.classList.toggle("hidden", !canEval);
  if (!canEval && !$("#view-eval").classList.contains("hidden")) switchView("ask");

  const canIngest = Boolean(store.user?.is_superuser) || permissions.has("ingest:write");
  const knowledgeNav = document.querySelector('.nav-item[data-view="knowledge"]');
  if (knowledgeNav) knowledgeNav.classList.toggle("hidden", !canIngest);
  if (!canIngest && !$("#view-knowledge").classList.contains("hidden")) switchView("ask");
}

async function login(username, password) {
  const body = new URLSearchParams({ username, password });
  const response = await fetch("/api/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body,
  });
  if (!response.ok) throw new Error(await responseError(response));
  setTokens(await response.json());
  await loadSession();
  showShell();
}

async function loadSession() {
  let response;
  try {
    response = await api("/api/meta");
  } catch (error) {
    // 本地缓存的行业可能已被删除：清掉后回退到服务端默认行业
    if (!store.industry) throw error;
    store.industry = "";
    localStorage.removeItem("cl_industry");
    response = await api("/api/meta");
  }
  const meta = await response.json();
  store.meta = meta;
  store.user = meta.user;
  const names = (meta.industries || []).map((item) => item.name);
  if (!names.includes(store.industry)) {
    store.industry = meta.industry.name;
  }
  localStorage.setItem("cl_industry", store.industry);
  applyPermissions();
  renderIndustryOptions();
  $("#industry-create").classList.toggle("hidden", !meta.can_manage_industry);
  $("#user-chip").textContent = `${meta.user.username}${meta.user.is_superuser ? " · admin" : ""}`;
  $("#version").textContent = `v${meta.version}`;

  await loadConversations();
  if (store.conversations.length) {
    await openConversation(store.conversations[0].id);
  } else {
    newConversation();
  }
}

function renderIndustryOptions() {
  const items = store.meta?.industries || [];
  const select = $("#industry-select");
  select.innerHTML = items
    .map(
      (item) =>
        `<option value="${escapeHtml(item.name)}">${escapeHtml(item.label || item.name)}${
          item.documents ? ` · ${item.documents} 篇` : ""
        }</option>`,
    )
    .join("");
  select.value = store.industry;

  const template = $("#industry-template");
  if (template) {
    template.innerHTML =
      items.map((item) => `<option value="${escapeHtml(item.name)}">${escapeHtml(item.label || item.name)}</option>`).join("") +
      '<option value="">空白本体</option>';
  }
}

async function switchIndustry(name) {
  if (!name || name === store.industry) return;
  if (store.streaming) {
    toast("当前问答仍在生成，请结束后再切换行业", true);
    $("#industry-select").value = store.industry;
    return;
  }
  store.industry = name;
  localStorage.setItem("cl_industry", name);
  store.runsOffset = 0;
  store.runsTotal = 0;
  store.evalPoints = [];
  store.knowledge = null;
  store.knowledgeJobs = [];
  try {
    await loadSession();
    switchView("ask");
    toast(`已切换到 ${store.meta.industry.label || name}`);
  } catch (error) {
    toast(error.message, true);
  }
}

function openIndustryModal() {
  if (!store.meta?.can_manage_industry) return;
  renderIndustryOptions();
  const form = $("#industry-form");
  form.reset();
  $("#industry-modal").classList.remove("hidden");
  form.name.focus();
}

function closeIndustryModal() {
  $("#industry-modal").classList.add("hidden");
}

async function createIndustry(form) {
  const payload = {
    name: form.name.value.trim().toLowerCase(),
    label: form.label.value.trim(),
    description: form.description.value.trim(),
    template: form.template.value,
  };
  const button = $("button[type=submit]", form);
  button.disabled = true;
  try {
    const response = await api("/api/industries", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    const created = await response.json();
    closeIndustryModal();
    store.industry = created.name;
    localStorage.setItem("cl_industry", created.name);
    await loadSession();
    switchView("ask");
    toast(`行业「${created.label || created.name}」已创建，可开始导入数据`);
  } catch (error) {
    toast(error.message, true);
  } finally {
    button.disabled = false;
  }
}

function logout() {
  clearTokens();
  showLogin();
}

/* ---------------- 视图切换 ---------------- */

function switchView(view) {
  $$(".nav-item").forEach((item) => item.classList.toggle("active", item.dataset.view === view));
  $$(".view").forEach((section) => section.classList.toggle("hidden", section.id !== `view-${view}`));
  const [title, subtitle] = VIEW_META[view] || VIEW_META.ask;
  $("#view-title").textContent = title;
  $("#view-subtitle").textContent = subtitle;
  if (view === "history") loadRuns(true);
  if (view === "usage") loadUsage();
  if (view === "eval") loadEval();
  if (view === "knowledge") loadKnowledge();
}

/* ---------------- 会话 ---------------- */

function updateConversationHeader() {
  $("#conversation-title").textContent = store.conversationTitle || "新会话";
  const compressed = store.conversationSummary ? " · 早期对话已压缩" : "";
  $("#conversation-meta").textContent = store.conversationId
    ? `${store.conversationMessages.length} 条消息${compressed} · 追问自动携带上下文`
    : "开始提问即创建会话，后续追问自动携带上下文";
}

function renderThread() {
  const card = $("#thread-card");
  const thread = $("#thread");
  if (!store.conversationMessages.length) {
    card.classList.add("hidden");
    thread.innerHTML = "";
    updateConversationHeader();
    return;
  }
  card.classList.remove("hidden");
  $("#thread-meta").textContent = `${store.conversationMessages.length} 条消息`;
  thread.innerHTML = store.conversationMessages
    .map((message) => {
      if (message.role === "user") {
        return `<div class="msg user"><span class="msg-role">你</span><div class="bubble">${escapeHtml(
          message.content,
        )}</div></div>`;
      }
      return `<div class="msg assistant"><span class="msg-role">ChainLens</span><div class="bubble markdown">${renderMarkdown(
        message.content,
      )}</div></div>`;
    })
    .join("");
  updateConversationHeader();
  thread.scrollTop = thread.scrollHeight;
}

function renderConversationList() {
  const list = $("#conversation-list");
  if (!store.conversations.length) {
    list.innerHTML = '<p class="empty">还没有会话，直接提问即可创建。</p>';
    return;
  }
  list.innerHTML = store.conversations
    .map(
      (item) => `
      <div class="conv-item${item.id === store.conversationId ? " active" : ""}" data-id="${item.id}" role="button" tabindex="0">
        <span class="conv-name">${escapeHtml(item.title)}</span>
        <span class="conv-sub">${formatTime(item.updated_at)} · ${item.message_count} 条</span>
        <button class="conv-del" type="button" data-id="${item.id}" title="删除会话">×</button>
      </div>`,
    )
    .join("");
}

async function loadConversations() {
  try {
    const response = await api("/api/conversations?limit=30");
    const data = await response.json();
    store.conversations = data.items;
    renderConversationList();
  } catch (error) {
    toast(error.message, true);
  }
}

async function openConversation(conversationId) {
  try {
    const response = await api(`/api/conversations/${conversationId}`);
    const data = await response.json();
    store.conversationId = data.id;
    store.conversationTitle = data.title;
    store.conversationSummary = data.summary || "";
    store.conversationMessages = data.messages || [];
    renderThread();
    renderConversationList();
    resetAnswer();
    $("#timeline").innerHTML = '<li class="empty">历史会话已加载，继续提问会结合上面的对话。</li>';
    const lastAssistant = [...store.conversationMessages].reverse().find((message) => message.role === "assistant");
    if (lastAssistant && lastAssistant.content) {
      store.currentRunId = lastAssistant.run_id || null;
      $("#answer").innerHTML = renderMarkdown(lastAssistant.content);
      $("#answer-meta").innerHTML = '<span class="chip">历史回答</span>';
      $("#answer-card").classList.remove("hidden");
      $("#feedback-state").textContent = lastAssistant.run_id ? "可评价最近一次回答" : "";
      if (lastAssistant.run_id) {
        try {
          const runResponse = await api(`/api/runs/${lastAssistant.run_id}`);
          const run = await runResponse.json();
          renderSources("#answer-sources", run.sources);
        } catch {
          /* 来源加载失败不影响会话回放 */
        }
      }
    }
    switchView("ask");
  } catch (error) {
    toast(error.message, true);
  }
}

function newConversation() {
  store.conversationId = null;
  store.conversationTitle = "";
  store.conversationSummary = "";
  store.conversationMessages = [];
  renderThread();
  renderConversationList();
  resetAnswer();
  $("#timeline").innerHTML = '<li class="empty">新会话已就绪，直接提问即可。</li>';
  $("#stream-state").className = "status idle";
  $("#stream-state").textContent = "待命";
}

async function refreshActiveConversation() {
  if (!store.conversationId) return;
  try {
    const response = await api(`/api/conversations/${store.conversationId}`);
    const data = await response.json();
    store.conversationTitle = data.title;
    store.conversationSummary = data.summary || "";
    store.conversationMessages = data.messages || [];
    renderThread();
    renderConversationList();
  } catch {
    /* 刷新失败不阻断问答 */
  }
}

async function deleteConversation(conversationId) {
  if (!window.confirm("删除这个会话及其消息？")) return;
  try {
    await api(`/api/conversations/${conversationId}`, { method: "DELETE" });
    if (store.conversationId === conversationId) newConversation();
    await loadConversations();
    toast("会话已删除");
  } catch (error) {
    toast(error.message, true);
  }
}

/* ---------------- Markdown ---------------- */

function renderMarkdown(text) {
  const lines = escapeHtml(text || "").split(/\r?\n/);
  const out = [];
  let inList = false;
  let inCode = false;
  let codeBuffer = [];

  const inline = (value) =>
    value
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/\[S(\d+)\]/g, '<span class="cite" data-cite="S$1" title="查看引用来源">S$1</span>');

  const closeList = () => {
    if (inList) {
      out.push("</ul>");
      inList = false;
    }
  };

  for (const line of lines) {
    if (line.trim().startsWith("```")) {
      closeList();
      if (inCode) {
        out.push(`<pre><code>${codeBuffer.join("\n")}</code></pre>`);
        codeBuffer = [];
        inCode = false;
      } else {
        inCode = true;
      }
      continue;
    }
    if (inCode) {
      codeBuffer.push(line);
      continue;
    }
    if (/^\s*[-*]\s+/.test(line)) {
      if (!inList) {
        out.push("<ul>");
        inList = true;
      }
      out.push(`<li>${inline(line.replace(/^\s*[-*]\s+/, ""))}</li>`);
      continue;
    }
    closeList();
    if (/^###\s+/.test(line)) {
      out.push(`<h4>${inline(line.replace(/^###\s+/, ""))}</h4>`);
    } else if (/^##\s+/.test(line)) {
      out.push(`<h3>${inline(line.replace(/^##\s+/, ""))}</h3>`);
    } else if (/^#\s+/.test(line)) {
      out.push(`<h3>${inline(line.replace(/^#\s+/, ""))}</h3>`);
    } else if (/^>\s?/.test(line)) {
      out.push(`<blockquote>${inline(line.replace(/^>\s?/, ""))}</blockquote>`);
    } else if (line.trim()) {
      out.push(`<p>${inline(line)}</p>`);
    }
  }
  closeList();
  if (inCode) out.push(`<pre><code>${codeBuffer.join("\n")}</code></pre>`);
  return out.join("\n");
}

/* ---------------- 问答 ---------------- */

function renderSources(selector, sources) {
  const box = $(selector);
  if (!box) return;
  if (!Array.isArray(sources) || !sources.length) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  const prefix = selector.replace(/^#/, "");
  box.classList.remove("hidden");
  box.innerHTML = `
    <div class="sources-head">引用来源<span class="muted">${sources.length} 条</span></div>
    ${sources
      .map(
        (item) => `
      <div class="source" id="${prefix}-${item.label}">
        <span class="source-label">${escapeHtml(item.label || "")}</span>
        <div class="source-body">
          <div class="source-title">${escapeHtml(item.title || "未知来源")}</div>
          <p>${escapeHtml(item.snippet || "")}</p>
        </div>
        ${
          /^https?:/i.test(item.source || "")
            ? `<a class="source-link" href="${escapeHtml(item.source)}" target="_blank" rel="noopener">原文</a>`
            : ""
        }
      </div>`,
      )
      .join("")}`;
}

function focusCitation(sourcesSelector, label) {
  if (!label) return;
  const target = document.getElementById(`${sourcesSelector.replace(/^#/, "")}-${label}`);
  if (!target) {
    toast("这条引用没有来源记录", true);
    return;
  }
  target.classList.add("flash");
  target.scrollIntoView({ behavior: "smooth", block: "center" });
  setTimeout(() => target.classList.remove("flash"), 1600);
}

function resetAnswer() {
  store.currentRunId = null;
  $("#answer-card").classList.add("hidden");
  $("#answer").classList.remove("streaming");
  $("#answer").innerHTML = "";
  renderSources("#answer-sources", []);
  $("#answer-meta").innerHTML = "";
  $("#feedback-state").textContent = "";
  $$("#feedback [data-rating]").forEach((button) => button.classList.remove("active"));
  $("#graph-meta").textContent = "—";
  $("#graph-canvas").innerHTML = '<p class="empty">问答完成后自动加载命中的实体子图。</p>';
  $("#graph-legend").innerHTML = "";
}

function setStreaming(active) {
  store.streaming = active;
  const button = $("#ask-btn");
  button.disabled = active;
  button.textContent = active ? "分析中…" : "开始分析";
  const state = $("#stream-state");
  if (active) {
    state.className = "status running";
    state.textContent = "运行中";
  } else if (!state.classList.contains("ok") && !state.classList.contains("error")) {
    state.className = "status idle";
    state.textContent = "待命";
  }
}

function addStep(node, title, summary, done = true) {
  const timeline = $("#timeline");
  const empty = $(".empty", timeline);
  if (empty) empty.remove();
  const item = document.createElement("li");
  item.className = `step${done ? " done" : ""}`;
  const dot = document.createElement("span");
  dot.className = "dot";
  const body = document.createElement("div");
  const heading = document.createElement("strong");
  heading.textContent = title;
  const text = document.createElement("p");
  text.textContent = summary;
  body.append(heading, text);
  item.append(dot, body);
  timeline.append(item);
  item.scrollIntoView({ block: "nearest", behavior: "smooth" });
  return item;
}

function updateStep(item, summary) {
  const text = $("p", item);
  if (text) text.textContent = summary;
}

function stepSummary(node, update) {
  if (!update || typeof update !== "object") return "完成";
  if (node === "planner") {
    const plan = Array.isArray(update.plan) ? update.plan : [];
    const entities = Array.isArray(update.seed_entities) ? update.seed_entities : [];
    return `拆解 ${plan.length} 个子问题${entities.length ? ` · 实体：${entities.join("、")}` : ""}`;
  }
  if (node === "graph_scout") {
    const contexts = Array.isArray(update.graph_evidence) ? update.graph_evidence : [];
    const nodes = contexts.reduce((sum, item) => sum + (item.nodes || []).length, 0);
    const edges = contexts.reduce((sum, item) => sum + (item.edges || []).length, 0);
    return `命中 ${nodes} 个节点 / ${edges} 条关系${update.degraded ? " · 已降级" : ""}`;
  }
  if (node === "doc_scout") {
    return `召回 ${(update.doc_evidence || []).length} 条文档证据`;
  }
  if (node === "analyst") {
    return truncate(update.analysis, 150) || "分析完成";
  }
  if (node === "critic") {
    if (update.needs_revision) return `需要补充证据：${truncate(update.critique, 130)}`;
    return `证据充分${update.critique ? "：" + truncate(update.critique, 130) : ""}`;
  }
  if (node === "writer") {
    return "生成带引用的最终报告";
  }
  return "完成";
}

function answerMeta(data) {
  const chips = [];
  if (data.latency_ms !== undefined) chips.push(`<span class="chip">${(data.latency_ms / 1000).toFixed(1)} s</span>`);
  if (data.first_token_ms) chips.push(`<span class="chip">首字 ${(data.first_token_ms / 1000).toFixed(1)} s</span>`);
  if (data.tokens_per_second) chips.push(`<span class="chip">${data.tokens_per_second} tok/s</span>`);
  if (data.tokens) chips.push(`<span class="chip">${formatNumber(data.tokens)} tokens</span>`);
  if (data.cost !== undefined) chips.push(`<span class="chip">${formatCost(data.cost)}</span>`);
  if (data.rounds) chips.push(`<span class="chip">${data.rounds} 轮</span>`);
  if (data.citations) chips.push(`<span class="chip">${data.citations} 处引用</span>`);
  if (data.cached) chips.push('<span class="chip accent">缓存命中</span>');
  return chips.join("");
}

function parseFrame(frame) {
  let event = "message";
  const dataLines = [];
  for (const line of frame.split("\n")) {
    if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
  }
  let data = {};
  const raw = dataLines.join("\n");
  if (raw) {
    try {
      data = JSON.parse(raw);
    } catch {
      data = { raw };
    }
  }
  return { event, data };
}

async function ask(question) {
  resetAnswer();
  setStreaming(true);
  const timeline = $("#timeline");
  timeline.innerHTML = "";
  addStep("start", "请求已提交", "正在创建 Agent 会话…");

  const payload = {
    question,
    thread_id: newThreadId(),
    conversation_id: store.conversationId,
    retrieval_mode: $("#mode").value,
    use_critic: $("#critic").checked,
  };

  const headers = { "Content-Type": "application/json" };
  if (store.token) headers.Authorization = `Bearer ${store.token}`;
  if (store.industry) headers["X-Industry"] = store.industry;

  let response;
  try {
    response = await fetch("/api/ask", { method: "POST", headers, body: JSON.stringify(payload) });
    if (response.status === 401 && (await refreshToken())) {
      headers.Authorization = `Bearer ${store.token}`;
      response = await fetch("/api/ask", { method: "POST", headers, body: JSON.stringify(payload) });
    }
    if (!response.ok) throw new Error(await responseError(response));
  } catch (error) {
    setStreaming(false);
    $("#stream-state").className = "status error";
    $("#stream-state").textContent = "失败";
    addStep("error", "请求失败", error.message);
    toast(error.message, true);
    return;
  }

  const ctx = { report: "", seedEntities: [], steps: {} };
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const frames = buffer.split("\n\n");
      buffer = frames.pop() || "";
      for (const frame of frames) {
        if (!frame.trim()) continue;
        const { event, data } = parseFrame(frame);
        if (event === "start") {
          if (data.conversation_id) {
            const isNew = !store.conversationId;
            store.conversationId = data.conversation_id;
            if (isNew) store.conversationTitle = truncate(question, 30);
          }
          store.conversationMessages.push({ role: "user", content: question, run_id: null });
          renderThread();
          continue;
        }
        if (event === "done") {
          const meta = $("#stream-state");
          meta.className = "status ok";
          meta.textContent = "完成";
          $("#answer").classList.remove("streaming");
          if (data.conversation_id) store.conversationId = data.conversation_id;
          store.currentRunId = data.run_id || null;
          $("#answer-meta").innerHTML = answerMeta(data);
          $("#answer-card").classList.remove("hidden");
          if (ctx.report) $("#answer").innerHTML = renderMarkdown(ctx.report);
          renderSources("#answer-sources", data.sources);
          if (ctx.steps.writer) ctx.steps.writer.classList.add("done");
          if (data.run_id) {
            $("#feedback-state").textContent = "已记录本次运行";
          }
          if (ctx.seedEntities.length) loadGraph(ctx.seedEntities, 2, "panel");
          continue;
        }
        if (event === "error") {
          const meta = $("#stream-state");
          meta.className = "status error";
          meta.textContent = "失败";
          $("#answer").classList.remove("streaming");
          addStep("error", "运行失败", data.error || "未知错误");
          toast(data.error || "运行失败", true);
          await refreshActiveConversation();
          continue;
        }
        if (event === "token") {
          if (!data.content) continue;
          ctx.report += data.content;
          $("#answer-card").classList.remove("hidden");
          $("#answer").classList.add("streaming");
          if (!ctx.steps.writer) {
            ctx.steps.writer = addStep("writer", NODE_LABELS.writer, "正在流式生成报告…", false);
          }
          updateStep(ctx.steps.writer, `已生成 ${ctx.report.length} 字`);
          $("#answer-meta").innerHTML = '<span class="chip accent">流式生成中…</span>';
          const now = Date.now();
          if (now - (ctx.lastPaint || 0) > 120) {
            ctx.lastPaint = now;
            $("#answer").innerHTML = renderMarkdown(ctx.report);
          }
          continue;
        }
        if (!NODE_LABELS[event]) continue;
        const update = data.update || {};
        if (event === "planner" && Array.isArray(update.seed_entities)) {
          ctx.seedEntities = update.seed_entities;
        }
        if (event === "writer" && update.final_report) {
          ctx.report = update.final_report;
          $("#answer").innerHTML = renderMarkdown(ctx.report);
          $("#answer").classList.remove("streaming");
          $("#answer-card").classList.remove("hidden");
          if (ctx.steps.writer) ctx.steps.writer.classList.add("done");
        }
        if (ctx.steps[event]) {
          updateStep(ctx.steps[event], stepSummary(event, update));
        } else {
          ctx.steps[event] = addStep(event, NODE_LABELS[event], stepSummary(event, update));
        }
      }
    }
  } catch (error) {
    addStep("error", "连接中断", error.message);
    toast("流式连接中断", true);
  } finally {
    const state = $("#stream-state");
    const terminal = state.classList.contains("ok") || state.classList.contains("error");
    $("#answer").classList.remove("streaming");
    setStreaming(false);
    if (!terminal) {
      state.className = "status ok";
      state.textContent = "完成";
    }
    await refreshActiveConversation();
    if (store.conversationId) await loadConversations();
  }
}

/* ---------------- 图谱 ---------------- */

function svgElement(tag, attributes = {}) {
  const element = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, String(value));
  return element;
}

function colorFor(type) {
  let hash = 0;
  for (const char of String(type || "unknown")) hash = (hash * 31 + char.charCodeAt(0)) >>> 0;
  return PALETTE[hash % PALETTE.length];
}

function renderGraph(container, data, metaElement, legendElement) {
  const nodes = Array.isArray(data.nodes) ? data.nodes : [];
  const edges = Array.isArray(data.edges) ? data.edges : [];
  container.innerHTML = "";
  if (legendElement) legendElement.innerHTML = "";

  if (!nodes.length) {
    container.innerHTML = '<p class="empty">没有命中实体，换一个公司名或环节名试试。</p>';
    if (metaElement) metaElement.textContent = "0 节点";
    return;
  }

  const width = container.clientWidth || 520;
  const height = container.clientHeight || 330;
  const index = new Map(nodes.map((node) => [node.name, node]));
  const validEdges = edges.filter((edge) => index.has(edge.head) && index.has(edge.tail));
  const degree = new Map(nodes.map((node) => [node.name, 0]));
  validEdges.forEach((edge) => {
    degree.set(edge.head, (degree.get(edge.head) || 0) + 1);
    degree.set(edge.tail, (degree.get(edge.tail) || 0) + 1);
  });

  const graphNodes = nodes.map((node, i) => ({
    ...node,
    x: width / 2 + Math.cos((i / nodes.length) * Math.PI * 2) * width * 0.22,
    y: height / 2 + Math.sin((i / nodes.length) * Math.PI * 2) * height * 0.22,
    vx: 0,
    vy: 0,
  }));
  const position = new Map(graphNodes.map((node) => [node.name, node]));

  // 轻量力导向布局：斥力 + 边弹簧 + 向心引力
  const k = Math.sqrt((width * height) / Math.max(graphNodes.length, 1)) * 0.5;
  for (let iteration = 0; iteration < 300; iteration += 1) {
    const alpha = 1 - iteration / 320;
    for (let i = 0; i < graphNodes.length; i += 1) {
      for (let j = i + 1; j < graphNodes.length; j += 1) {
        const a = graphNodes[i];
        const b = graphNodes[j];
        let dx = b.x - a.x;
        let dy = b.y - a.y;
        const distance = Math.sqrt(dx * dx + dy * dy) || 0.01;
        const force = Math.min((k * k) / (distance * distance), 60);
        dx /= distance;
        dy /= distance;
        a.vx -= dx * force;
        a.vy -= dy * force;
        b.vx += dx * force;
        b.vy += dy * force;
      }
    }
    for (const edge of validEdges) {
      const a = position.get(edge.head);
      const b = position.get(edge.tail);
      if (!a || !b) continue;
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const distance = Math.sqrt(dx * dx + dy * dy) || 0.01;
      const force = (distance - k * 1.45) * 0.035;
      a.vx += (dx / distance) * force;
      a.vy += (dy / distance) * force;
      b.vx -= (dx / distance) * force;
      b.vy -= (dy / distance) * force;
    }
    for (const node of graphNodes) {
      node.vx += (width / 2 - node.x) * 0.006;
      node.vy += (height / 2 - node.y) * 0.006;
      node.vx *= 0.84;
      node.vy *= 0.84;
      node.x = Math.max(36, Math.min(width - 36, node.x + node.vx * alpha));
      node.y = Math.max(28, Math.min(height - 28, node.y + node.vy * alpha));
    }
  }

  const svg = svgElement("svg", { viewBox: `0 0 ${width} ${height}`, role: "img" });
  const edgeLayer = svgElement("g");
  const nodeLayer = svgElement("g");
  svg.append(edgeLayer, nodeLayer);

  const edgeElements = [];
  for (const edge of validEdges) {
    const a = position.get(edge.head);
    const b = position.get(edge.tail);
    const line = svgElement("line", {
      x1: a.x,
      y1: a.y,
      x2: b.x,
      y2: b.y,
      stroke: "rgba(148,163,184,0.28)",
      "stroke-width": 1.2,
    });
    edgeLayer.append(line);
    let label = null;
    if (validEdges.length <= 36) {
      label = svgElement("text", {
        x: (a.x + b.x) / 2,
        y: (a.y + b.y) / 2 - 3,
        fill: "#8b9ab8",
        "font-size": 9,
        "text-anchor": "middle",
        stroke: "#0a1120",
        "stroke-width": 3,
        "paint-order": "stroke",
      });
      label.textContent = edge.relation || "";
      edgeLayer.append(label);
    }
    edgeElements.push({ edge, line, label, a, b });
  }

  const nodeElements = new Map();
  for (const node of graphNodes) {
    const group = svgElement("g", { style: "cursor:pointer" });
    const radius = 5.5 + Math.min(degree.get(node.name) || 0, 6) * 0.9;
    const circle = svgElement("circle", {
      cx: node.x,
      cy: node.y,
      r: radius,
      fill: colorFor(node.type),
      stroke: "rgba(231,237,251,0.55)",
      "stroke-width": 1,
    });
    const title = svgElement("title");
    title.textContent = `${node.name}${node.type ? ` · ${node.type}` : ""}${node.description ? `\n${node.description}` : ""}`;
    circle.append(title);
    const label = svgElement("text", {
      x: node.x,
      y: node.y + radius + 13,
      fill: "#cfe0ff",
      "font-size": 10.5,
      "text-anchor": "middle",
      stroke: "#0a1120",
      "stroke-width": 3,
      "paint-order": "stroke",
    });
    label.textContent = node.name;
    group.append(circle, label);
    nodeLayer.append(group);
    nodeElements.set(node.name, { group, circle, label, node });
  }

  // 悬停高亮：节点 + 相邻边 + 相邻节点
  function highlight(name, active) {
    const neighbors = new Set([name]);
    edgeElements.forEach((item) => {
      if (item.edge.head === name) neighbors.add(item.edge.tail);
      if (item.edge.tail === name) neighbors.add(item.edge.head);
    });
    edgeElements.forEach((item) => {
      const connected = item.edge.head === name || item.edge.tail === name;
      item.line.style.opacity = active ? (connected ? "1" : "0.08") : "";
      item.line.style.stroke = active && connected ? "rgba(91,140,255,0.75)" : "";
      if (item.label) item.label.style.opacity = active ? (connected ? "1" : "0.05") : "";
    });
    nodeElements.forEach((item, nodeName) => {
      item.group.style.opacity = active ? (neighbors.has(nodeName) ? "1" : "0.18") : "";
    });
  }

  nodeElements.forEach((item, name) => {
    item.group.addEventListener("mouseenter", () => highlight(name, true));
    item.group.addEventListener("mouseleave", () => highlight(name, false));
  });

  container.append(svg);
  if (metaElement) metaElement.textContent = `${nodes.length} 节点 · ${validEdges.length} 关系`;

  if (legendElement) {
    const types = [...new Set(nodes.map((node) => node.type).filter(Boolean))];
    legendElement.innerHTML = types
      .map((type) => `<span><i style="background:${colorFor(type)}"></i>${escapeHtml(type)}</span>`)
      .join("");
  }
}

async function loadGraph(names, hops = 2, target = "panel") {
  const unique = [...new Set(names.filter(Boolean))];
  if (!unique.length) return;
  try {
    const response = await api(`/api/graph?names=${encodeURIComponent(unique.join(","))}&hops=${hops}`);
    const data = await response.json();
    if (target === "panel") {
      renderGraph($("#graph-canvas"), data, $("#graph-meta"), $("#graph-legend"));
    } else {
      renderGraph($("#graph-full"), data, null, $("#graph-full-legend"));
    }
  } catch (error) {
    toast(error.message, true);
  }
}

/* ---------------- 历史 ---------------- */

function runItem(run) {
  const item = document.createElement("button");
  item.type = "button";
  item.className = "run-item";
  item.dataset.id = String(run.id);

  const question = document.createElement("div");
  question.className = "run-q";
  question.textContent = run.question;

  const meta = document.createElement("div");
  meta.className = "run-meta";
  const statusClass = run.status === "ok" ? "ok" : "error";
  const statusText = run.status === "ok" ? (run.cached ? "缓存" : "成功") : "失败";
  meta.innerHTML = `
    <span>${formatTime(run.created_at)}</span>
    <span>${escapeHtml(run.retrieval_mode)}</span>
    <span>${(run.latency_ms / 1000).toFixed(1)} s</span>
    <span>${formatNumber(run.tokens)} tokens</span>
    <span class="badge ${statusClass}">${statusText}</span>
    ${run.feedback ? `<span>${run.feedback > 0 ? "👍" : "👎"}</span>` : ""}
  `;
  item.append(question, meta);
  return item;
}

async function loadRuns(reset = false) {
  if (reset) {
    store.runsOffset = 0;
    $("#run-list").innerHTML = '<p class="empty">加载中…</p>';
  }
  try {
    const response = await api(`/api/runs?limit=20&offset=${store.runsOffset}`);
    const data = await response.json();
    store.runsTotal = data.total;
    store.runsOffset += data.items.length;
    if (reset) $("#run-list").innerHTML = "";
    if (!data.items.length && reset) {
      $("#run-list").innerHTML = '<p class="empty">还没有运行记录，先去提一个问题。</p>';
    }
    data.items.forEach((run) => $("#run-list").append(runItem(run)));
    $("#load-more").classList.toggle("hidden", store.runsOffset >= store.runsTotal);
  } catch (error) {
    toast(error.message, true);
  }
}

async function openRun(runId) {
  try {
    const response = await api(`/api/runs/${runId}`);
    const run = await response.json();
    store.historyRunId = run.id;
    store.historyConversationId = run.conversation_id || null;
    $("#open-conversation").classList.toggle("hidden", !run.conversation_id);
    $$(".run-item").forEach((item) => item.classList.toggle("active", item.dataset.id === String(run.id)));
    $("#history-question").textContent = run.question;
    $("#history-meta").innerHTML = answerMeta(run);
    $("#history-answer").innerHTML = run.answer
      ? renderMarkdown(run.answer)
      : `<p class="muted">${escapeHtml(run.error || "本次运行没有生成答案。")}</p>`;
    renderSources("#history-sources", run.sources);
    $("#history-feedback-state").textContent =
      run.feedback > 0 ? "已标记为有用" : run.feedback < 0 ? "已标记为无用" : "尚未评价";
    $$("#history-feedback [data-rating]").forEach((button) => {
      button.classList.toggle("active", Number(button.dataset.rating) === run.feedback);
    });
    $("#history-detail").classList.remove("hidden");
    $("#history-detail").scrollIntoView({ behavior: "smooth", block: "nearest" });
  } catch (error) {
    toast(error.message, true);
  }
}

async function sendFeedback(runId, rating, stateElement) {
  if (!runId) {
    toast("运行记录尚未生成，暂时无法评价", true);
    return;
  }
  try {
    const response = await api(`/api/runs/${runId}/feedback`, {
      method: "POST",
      body: JSON.stringify({ rating, note: "" }),
    });
    const data = await response.json();
    stateElement.textContent = data.feedback > 0 ? "已标记为有用" : data.feedback < 0 ? "已标记为无用" : "已取消评价";
    toast("反馈已记录");
  } catch (error) {
    toast(error.message, true);
  }
}

/* ---------------- 用量 ---------------- */

async function loadUsage() {
  try {
    const response = await api("/api/usage/summary?days=14");
    const data = await response.json();
    const positive = data.feedback_positive;
    const negative = data.feedback_negative;
    const satisfaction = positive + negative ? Math.round((positive / (positive + negative)) * 100) : 0;
    const ttft = data.p50_first_token_ms ? `${(data.p50_first_token_ms / 1000).toFixed(1)} s` : "—";
    const ttftP95 = data.p95_first_token_ms ? `${(data.p95_first_token_ms / 1000).toFixed(1)} s` : "—";
    const throughput = data.avg_tokens_per_second ? `${data.avg_tokens_per_second} tok/s` : "—";
    $("#usage-stats").innerHTML = `
      <div class="stat"><span>问答次数</span><strong>${formatNumber(data.runs)}</strong><small>缓存命中 ${formatNumber(data.cache_hits)} 次</small></div>
      <div class="stat"><span>Token 消耗</span><strong>${formatNumber(data.tokens)}</strong><small>输入 ${formatNumber(data.prompt_tokens)} / 输出 ${formatNumber(data.completion_tokens)}</small></div>
      <div class="stat"><span>预估成本</span><strong>${formatCost(data.cost)}</strong><small>按配置单价计算</small></div>
      <div class="stat"><span>平均延迟</span><strong>${(data.avg_latency_ms / 1000).toFixed(1)} s</strong><small>满意度 ${satisfaction}% · 👍 ${positive} / 👎 ${negative}</small></div>
      <div class="stat"><span>流式体验</span><strong>首字 ${ttft}</strong><small>P95 ${ttftP95} · 生成 ${throughput}</small></div>
    `;

    const chart = $("#usage-chart");
    chart.innerHTML = "";
    if (!data.daily.length) {
      chart.innerHTML = '<p class="empty">最近 14 天没有运行记录。</p>';
      $("#usage-table").innerHTML = "";
      return;
    }
    const maxTokens = Math.max(...data.daily.map((item) => item.tokens), 1);
    data.daily.forEach((item) => {
      const column = document.createElement("div");
      column.className = "bar-col";
      column.title = `${item.date} · ${formatNumber(item.tokens)} tokens · ${formatCost(item.cost)}`;
      const bar = document.createElement("div");
      bar.className = "bar";
      bar.style.height = `${Math.max((item.tokens / maxTokens) * 100, 2)}%`;
      const label = document.createElement("span");
      label.className = "bar-label";
      label.textContent = item.date.slice(5);
      column.append(bar, label);
      chart.append(column);
    });

    const rows = [...data.daily]
      .reverse()
      .map(
        (item) => `<tr>
          <td>${item.date}</td>
          <td class="num">${formatNumber(item.runs)}</td>
          <td class="num">${formatNumber(item.tokens)}</td>
          <td class="num">${item.avg_first_token_ms ? `${(item.avg_first_token_ms / 1000).toFixed(1)} s` : "—"}</td>
          <td class="num">${formatCost(item.cost)}</td>
        </tr>`,
      )
      .join("");
    $("#usage-table").innerHTML = `<table>
      <thead><tr><th>日期</th><th>问答</th><th>Token</th><th>首字</th><th>成本</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
  } catch (error) {
    toast(error.message, true);
  }
}

/* ---------------- 评测趋势 ---------------- */

const EVAL_METRICS = {
  evidence_recall: "证据召回",
  context_precision: "上下文精确率",
  entity_recall: "实体召回",
  answer_entity_coverage: "答案实体覆盖",
  citation_validity: "引用有效性",
  faithfulness: "Faithfulness",
  relevance: "Relevance",
  correctness: "Correctness",
};

function formatMetric(value) {
  const number = Number(value);
  return value === null || value === undefined || Number.isNaN(number) ? "—" : number.toFixed(3);
}

function formatThreshold(rule) {
  if (!rule || typeof rule !== "object") return rule === null || rule === undefined ? "—" : String(rule);
  const parts = [];
  if (rule.min !== undefined && rule.min !== null) parts.push(`min ${Number(rule.min).toFixed(3)}`);
  if (rule.max !== undefined && rule.max !== null) parts.push(`max ${formatNumber(rule.max)}`);
  if (rule.optional) parts.push("可选");
  return parts.join(" / ") || "—";
}

function evalAxisLabel(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  const hour = String(date.getHours()).padStart(2, "0");
  const minute = String(date.getMinutes()).padStart(2, "0");
  return `${month}-${day} ${hour}:${minute}`;
}

async function loadEval() {
  try {
    const response = await api("/api/evals/trend?limit=20");
    const data = await response.json();
    store.evalPoints = data.points || [];
    renderEvalStats();
    renderEvalChart();
    renderEvalTable();
    if (store.evalDetailId) {
      renderEvalDetail(store.evalDetailId);
    } else {
      $("#eval-detail-card").classList.add("hidden");
    }
  } catch (error) {
    toast(error.message, true);
  }
}

function renderEvalStats() {
  const points = store.evalPoints;
  if (!points.length) {
    $("#eval-stats").innerHTML = "";
    return;
  }
  const latest = points[points.length - 1];
  const metrics = latest.metrics || {};
  const gateChip = latest.passed
    ? '<span class="chip ok">门禁通过</span>'
    : '<span class="chip danger">门禁未通过</span>';
  $("#eval-stats").innerHTML = `
    <div class="stat"><span>最新门禁</span><strong>${latest.passed ? "PASS" : "FAIL"}</strong><small>${gateChip} · ${latest.samples} 题 · ${formatTime(latest.created_at)}</small></div>
    <div class="stat"><span>Correctness</span><strong>${formatMetric(metrics.correctness)}</strong><small>Faithfulness ${formatMetric(metrics.faithfulness)} · Relevance ${formatMetric(metrics.relevance)}</small></div>
    <div class="stat"><span>证据召回</span><strong>${formatMetric(metrics.evidence_recall)}</strong><small>上下文精确率 ${formatMetric(metrics.context_precision)}</small></div>
    <div class="stat"><span>引用有效性</span><strong>${formatMetric(metrics.citation_validity)}</strong><small>实体召回 ${formatMetric(metrics.entity_recall)}</small></div>
    <div class="stat"><span>P95 延迟</span><strong>${metrics.latency_p95_ms ? `${(metrics.latency_p95_ms / 1000).toFixed(1)} s` : "—"}</strong><small>平均 ${metrics.latency_avg_ms ? `${(metrics.latency_avg_ms / 1000).toFixed(1)} s` : "—"} · 答案覆盖 ${formatMetric(metrics.answer_entity_coverage)}</small></div>
  `;
}

function renderEvalChart() {
  const container = $("#eval-chart");
  const legend = $("#eval-legend");
  container.innerHTML = "";
  legend.innerHTML = "";
  if (!store.evalPoints.length) {
    container.innerHTML =
      '<p class="empty">还没有评测记录。运行 <code>python scripts/evaluate.py --gate --persist</code> 后即可看到趋势。</p>';
    return;
  }
  const metric = store.evalMetric;
  const series = store.evalPoints
    .map((item) => ({ item, value: Number(item.metrics?.[metric]) }))
    .filter((point) => Number.isFinite(point.value));
  if (!series.length) {
    container.innerHTML = `<p class="empty">当前记录没有 ${EVAL_METRICS[metric] || metric} 指标（可能使用了 --no-judge）。</p>`;
    return;
  }

  const width = 760;
  const height = 280;
  const pad = { left: 48, right: 20, top: 20, bottom: 38 };
  const plotWidth = width - pad.left - pad.right;
  const plotHeight = height - pad.top - pad.bottom;
  const pointX = (index) => pad.left + (series.length === 1 ? plotWidth / 2 : (index / (series.length - 1)) * plotWidth);
  const pointY = (value) => pad.top + (1 - Math.max(0, Math.min(1, value))) * plotHeight;
  const svg = svgElement("svg", {
    viewBox: `0 0 ${width} ${height}`,
    role: "img",
    "aria-label": `${EVAL_METRICS[metric] || metric}趋势`,
  });

  [0, 0.25, 0.5, 0.75, 1].forEach((value) => {
    const y = pointY(value);
    svg.append(svgElement("line", { x1: pad.left, x2: width - pad.right, y1: y, y2: y, class: "chart-grid" }));
    const label = svgElement("text", { x: pad.left - 10, y: y + 4, class: "chart-axis", "text-anchor": "end" });
    label.textContent = value.toFixed(2);
    svg.append(label);
  });

  const latest = store.evalPoints[store.evalPoints.length - 1];
  const rule = latest.thresholds?.[metric];
  if (rule && rule.min !== undefined && rule.min !== null) {
    const y = pointY(Number(rule.min));
    svg.append(svgElement("line", { x1: pad.left, x2: width - pad.right, y1: y, y2: y, class: "chart-baseline" }));
    const label = svgElement("text", {
      x: width - pad.right,
      y: y - 6,
      class: "chart-baseline-label",
      "text-anchor": "end",
    });
    label.textContent = `基线 ${Number(rule.min).toFixed(3)}`;
    svg.append(label);
  }

  const path = series
    .map((point, index) => `${index ? "L" : "M"}${pointX(index).toFixed(1)},${pointY(point.value).toFixed(1)}`)
    .join(" ");
  svg.append(svgElement("path", { d: path, class: "chart-line" }));

  series.forEach((point, index) => {
    const circle = svgElement("circle", {
      cx: pointX(index),
      cy: pointY(point.value),
      r: 4.5,
      class: `chart-point ${point.item.passed ? "pass" : "fail"}`,
    });
    const title = svgElement("title");
    title.textContent = `#${point.item.id} · ${formatTime(point.item.created_at)} · ${point.value.toFixed(3)} · ${
      point.item.passed ? "PASS" : "FAIL"
    }`;
    circle.append(title);
    svg.append(circle);
  });

  const labelEvery = Math.max(1, Math.ceil(series.length / 6));
  const drawn = new Set();
  series.forEach((point, index) => {
    if (index % labelEvery !== 0 && index !== series.length - 1) return;
    if (drawn.has(index)) return;
    drawn.add(index);
    const label = svgElement("text", {
      x: pointX(index),
      y: height - 14,
      class: "chart-axis",
      "text-anchor": "middle",
    });
    label.textContent = evalAxisLabel(point.item.created_at);
    svg.append(label);
  });

  container.append(svg);
  legend.innerHTML = `
    <span class="legend-item"><i class="dot"></i>${EVAL_METRICS[metric] || metric}</span>
    <span class="legend-item"><i class="dash"></i>基线阈值</span>
    <span class="legend-item"><i class="dot pass"></i>门禁通过</span>
    <span class="legend-item"><i class="dot fail"></i>门禁未通过</span>
  `;
}

function renderEvalTable() {
  const points = store.evalPoints;
  if (!points.length) {
    $("#eval-table").innerHTML = '<p class="empty">暂无评测记录。</p>';
    return;
  }
  const rows = [...points]
    .reverse()
    .map((item) => {
      const metrics = item.metrics || {};
      return `<tr class="clickable-row" data-id="${item.id}">
        <td>#${item.id}</td>
        <td>${formatTime(item.created_at)}</td>
        <td>${escapeHtml(item.mode)}</td>
        <td class="num">${item.samples}</td>
        <td class="num">${formatMetric(metrics.evidence_recall)}</td>
        <td class="num">${formatMetric(metrics.correctness)}</td>
        <td class="num">${formatMetric(metrics.citation_validity)}</td>
        <td>${item.passed ? '<span class="chip ok">PASS</span>' : '<span class="chip danger">FAIL</span>'}</td>
        <td class="muted">${escapeHtml(truncate(item.notes || item.source || "", 36))}</td>
      </tr>`;
    })
    .join("");
  $("#eval-table").innerHTML = `<table>
    <thead><tr><th>记录</th><th>时间</th><th>模式</th><th>题数</th><th>证据召回</th><th>Correctness</th><th>引用有效性</th><th>门禁</th><th>备注</th></tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

function renderEvalDetail(evalId) {
  const point = store.evalPoints.find((item) => item.id === evalId);
  if (!point) return;
  store.evalDetailId = evalId;
  const checks = point.gate?.checks || [];
  const rows = checks
    .map((check) => {
      const status = check.status === "pass" ? "PASS" : check.status === "fail" ? "FAIL" : "SKIP";
      const chipClass = check.status === "pass" ? "ok" : check.status === "fail" ? "danger" : "";
      return `<tr class="${check.status === "fail" ? "row-fail" : ""}">
        <td>${escapeHtml(check.name)}</td>
        <td class="num">${check.actual === null || check.actual === undefined ? "—" : escapeHtml(String(check.actual))}</td>
        <td>${escapeHtml(formatThreshold(check.threshold))}</td>
        <td><span class="chip ${chipClass}">${status}</span></td>
        <td class="muted">${escapeHtml(check.detail || "")}</td>
      </tr>`;
    })
    .join("");
  $("#eval-detail-card").classList.remove("hidden");
  $("#eval-detail-meta").textContent = `#${point.id} · ${formatTime(point.created_at)} · ${point.mode} · ${point.samples} 题`;
  $("#eval-detail").innerHTML = `<table>
    <thead><tr><th>检查项</th><th>实际</th><th>阈值</th><th>结果</th><th>说明</th></tr></thead>
    <tbody>${rows || '<tr><td colspan="5" class="empty">这条记录没有门禁明细。</td></tr>'}</tbody>
  </table>${point.notes ? `<p class="muted eval-note">备注：${escapeHtml(point.notes)}</p>` : ""}`;
}

/* ---------------- 知识库 ---------------- */

function formatDuration(ms) {
  const value = Number(ms || 0);
  if (!value) return "—";
  if (value < 1000) return `${value} ms`;
  const seconds = value / 1000;
  return seconds < 60 ? `${seconds.toFixed(1)} s` : `${(seconds / 60).toFixed(1)} min`;
}

function jobStatusChip(status) {
  const map = {
    success: ["ok", "成功"],
    partial: ["accent", "部分成功"],
    failed: ["danger", "失败"],
    running: ["accent", "运行中"],
  };
  const [cls, label] = map[status] || ["", status || "未知"];
  return `<span class="chip ${cls}">${escapeHtml(label)}</span>`;
}

async function loadKnowledge() {
  try {
    const [statusResponse, jobsResponse] = await Promise.all([
      api("/api/knowledge/status"),
      api("/api/knowledge/jobs?limit=20"),
    ]);
    store.knowledge = await statusResponse.json();
    store.knowledgeJobs = (await jobsResponse.json()).items || [];
    renderKnowledgeStats();
    renderKnowledgeJobs();
  } catch (error) {
    toast(error.message, true);
  }
}

function renderKnowledgeStats() {
  const data = store.knowledge;
  const container = $("#knowledge-stats");
  if (!data) {
    container.innerHTML = "";
    return;
  }
  const graph = data.graph || {};
  const schedule = data.schedule || {};
  const last = data.last_job;
  const running = data.running_job;
  const graphError = graph.error ? `异常：${truncate(graph.error, 40)}` : `${graph.backend || "graph"} · ${formatNumber(graph.edges)} 条关系`;
  const vectorBackend = data.vector_backend || "vector";
  const interval = schedule.interval_seconds ? `${Math.round(Number(schedule.interval_seconds) / 60)} 分钟` : "—";
  const fullEvery = Number(schedule.full_rebuild_hours) > 0 ? `${Number(schedule.full_rebuild_hours)} 小时` : "关闭";
  const lastLine = running
    ? "同步进行中…"
    : last
      ? `${last.mode === "full" ? "全量" : "增量"} · ${formatTime(last.started_at)}${last.duration_ms ? ` · ${formatDuration(last.duration_ms)}` : ""}`
      : "尚未执行";
  container.innerHTML = `
    <div class="stat"><span>文档 / 分块</span><strong>${formatNumber(data.documents)} / ${formatNumber(data.chunks)}</strong><small>来源文件 ${formatNumber(data.sources)} 个 · ${escapeHtml(data.industry)}</small></div>
    <div class="stat"><span>图谱规模</span><strong>${formatNumber(graph.nodes)}</strong><small>${escapeHtml(graphError)}</small></div>
    <div class="stat"><span>向量条目</span><strong>${formatNumber(data.vectors)}</strong><small>${escapeHtml(vectorBackend)} · 与分块一一对应</small></div>
    <div class="stat"><span>最近同步</span><strong>${running ? "RUNNING" : last ? escapeHtml(String(last.status).toUpperCase()) : "—"}</strong><small>${escapeHtml(lastLine)}</small></div>
    <div class="stat"><span>调度周期</span><strong>${escapeHtml(interval)}</strong><small>全量重建 ${escapeHtml(fullEvery)} · 扫描 ${escapeHtml(data.watch_dir || "—")}</small></div>
  `;
}

function renderKnowledgeResult(result, dryRun) {
  const container = $("#knowledge-result");
  container.classList.remove("hidden");
  if (dryRun) {
    const planned = result.planned || {};
    const sources = planned.sources || [];
    const list = sources.length
      ? `<p class="muted">待处理：${sources.slice(0, 8).map((item) => `<code>${escapeHtml(item)}</code>`).join("、")}${sources.length > 8 ? " 等" : ""}</p>`
      : "";
    container.innerHTML = `
      <h4>同步计划（未写入）</h4>
      <div class="knowledge-counts">
        <span class="chip ok">新增 ${formatNumber(planned.added)}</span>
        <span class="chip accent">更新 ${formatNumber(planned.updated)}</span>
        <span class="chip">跳过 ${formatNumber(planned.skipped)}</span>
        <span class="chip danger">删除 ${formatNumber(planned.removed)}</span>
        <span class="chip">未认领 ${formatNumber(planned.untracked)}</span>
      </div>
      ${list}
    `;
    return;
  }
  const errors = result.detail?.errors || [];
  container.innerHTML = `
    <h4>#${escapeHtml(result.id)} ${result.mode === "full" ? "全量重建" : "增量同步"} · ${jobStatusChip(result.status)}</h4>
    <div class="knowledge-counts">
      <span class="chip ok">新增 ${formatNumber(result.documents_added)}</span>
      <span class="chip accent">更新 ${formatNumber(result.documents_updated)}</span>
      <span class="chip">跳过 ${formatNumber(result.documents_skipped)}</span>
      <span class="chip danger">删除 ${formatNumber(result.documents_removed)}</span>
      <span class="chip">失败 ${formatNumber(result.documents_failed)}</span>
      <span class="chip">分块 +${formatNumber(result.chunks_added)}</span>
      <span class="chip">实体 +${formatNumber(result.entities_added)}</span>
      <span class="chip">关系 +${formatNumber(result.relations_added)}</span>
      <span class="chip">${escapeHtml(formatDuration(result.duration_ms))}</span>
    </div>
    <p class="muted">${escapeHtml(result.message || "")}</p>
    ${errors.length ? `<p class="muted">失败明细：${errors.slice(0, 5).map((item) => `<code>${escapeHtml(item.source)}</code> ${escapeHtml(truncate(item.error, 80))}`).join("；")}</p>` : ""}
  `;
}

function renderKnowledgeJobs() {
  const container = $("#knowledge-jobs");
  const jobs = store.knowledgeJobs;
  if (!jobs.length) {
    container.innerHTML = '<p class="empty">还没有同步任务。点击「查看计划」确认变更，或直接「立即同步」。</p>';
    return;
  }
  const rows = jobs
    .map(
      (job) => `<tr>
        <td>#${job.id}</td>
        <td>${formatTime(job.started_at)}</td>
        <td>${job.mode === "full" ? "全量" : "增量"}</td>
        <td>${job.trigger === "schedule" ? "定时" : job.trigger === "cli" ? "CLI" : "手动"}</td>
        <td>${jobStatusChip(job.status)}</td>
        <td class="num">${formatNumber(job.documents_added)}</td>
        <td class="num">${formatNumber(job.documents_updated)}</td>
        <td class="num">${formatNumber(job.documents_skipped)}</td>
        <td class="num">${formatNumber(job.documents_removed)}</td>
        <td class="num">${formatNumber(job.documents_failed)}</td>
        <td class="num">${escapeHtml(formatDuration(job.duration_ms))}</td>
        <td class="muted">${escapeHtml(truncate(job.message || "", 48))}</td>
      </tr>`,
    )
    .join("");
  container.innerHTML = `<table>
    <thead><tr><th>任务</th><th>开始时间</th><th>模式</th><th>触发</th><th>状态</th><th>新增</th><th>更新</th><th>跳过</th><th>删除</th><th>失败</th><th>耗时</th><th>说明</th></tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

async function refreshKnowledge(dryRun) {
  if (store.knowledgeBusy) return;
  const mode = $("#knowledge-mode").value;
  const buttons = [$("#knowledge-refresh"), $("#knowledge-dry-run"), $("#knowledge-reload")];
  const hint = $("#knowledge-hint");
  const originalHint = hint.textContent;
  store.knowledgeBusy = true;
  buttons.forEach((button) => (button.disabled = true));
  if (!dryRun) {
    hint.textContent =
      mode === "full"
        ? "全量重建进行中：正在清空当前行业图谱与向量并重新入库，请保持页面打开…"
        : "增量同步进行中：仅处理新增 / 变更 / 删除的文档，请保持页面打开…";
  }
  try {
    const response = await api("/api/knowledge/refresh", {
      method: "POST",
      body: JSON.stringify({ mode, dry_run: Boolean(dryRun) }),
    });
    const result = await response.json();
    renderKnowledgeResult(result, dryRun);
    toast(dryRun ? "已生成同步计划" : `同步完成：${result.status}`);
    await loadKnowledge();
  } catch (error) {
    toast(error.message, true);
  } finally {
    store.knowledgeBusy = false;
    buttons.forEach((button) => (button.disabled = false));
    hint.textContent = originalHint;
  }
}

/* ---------------- 事件绑定 ---------------- */

function bindEvents() {
  $("#login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const button = $("button[type=submit]", form);
    button.disabled = true;
    $("#login-error").textContent = "";
    try {
      await login(form.username.value.trim(), form.password.value);
      switchView("ask");
    } catch (error) {
      $("#login-error").textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });

  $("#logout").addEventListener("click", logout);

  $("#industry-select").addEventListener("change", (event) => switchIndustry(event.target.value));
  $("#industry-create").addEventListener("click", openIndustryModal);
  $("#industry-cancel").addEventListener("click", closeIndustryModal);
  $("#industry-form").addEventListener("submit", (event) => {
    event.preventDefault();
    createIndustry(event.currentTarget);
  });
  $("#industry-modal").addEventListener("click", (event) => {
    if (event.target.id === "industry-modal") closeIndustryModal();
  });

  ["#answer", "#history-answer"].forEach((selector) => {
    $(selector).addEventListener("click", (event) => {
      const cite = event.target.closest(".cite");
      if (!cite) return;
      focusCitation(selector === "#answer" ? "#answer-sources" : "#history-sources", cite.dataset.cite);
    });
  });

  $("#new-conversation").addEventListener("click", () => {
    newConversation();
    $("#question").focus();
  });

  $("#refresh-conversations").addEventListener("click", () => loadConversations());

  $("#conversation-list").addEventListener("click", (event) => {
    const remove = event.target.closest(".conv-del");
    if (remove) {
      event.stopPropagation();
      deleteConversation(Number(remove.dataset.id));
      return;
    }
    const item = event.target.closest(".conv-item");
    if (item) openConversation(Number(item.dataset.id));
  });

  $("#conversation-list").addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    const item = event.target.closest(".conv-item");
    if (!item) return;
    event.preventDefault();
    openConversation(Number(item.dataset.id));
  });

  $("#open-conversation").addEventListener("click", () => {
    if (store.historyConversationId) openConversation(store.historyConversationId);
  });

  $$(".nav-item").forEach((item) => {
    item.addEventListener("click", () => switchView(item.dataset.view));
  });

  $$("#examples button").forEach((button) => {
    button.addEventListener("click", () => {
      $("#question").value = button.textContent.trim();
      $("#question").focus();
    });
  });

  $("#ask-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if (store.streaming) return;
    const question = $("#question").value.trim();
    if (!question) return;
    ask(question);
  });

  $("#feedback").addEventListener("click", (event) => {
    const button = event.target.closest("[data-rating]");
    if (!button) return;
    $$("#feedback [data-rating]").forEach((item) => item.classList.toggle("active", item === button));
    sendFeedback(store.currentRunId, Number(button.dataset.rating), $("#feedback-state"));
  });

  $("#graph-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const names = $("#graph-names").value.split(/[,，\s]+/).filter(Boolean);
    loadGraph(names, Number($("#graph-hops").value), "full");
  });

  $("#refresh-runs").addEventListener("click", () => loadRuns(true));
  $("#load-more").addEventListener("click", () => loadRuns(false));

  $("#run-list").addEventListener("click", (event) => {
    const item = event.target.closest(".run-item");
    if (item) openRun(Number(item.dataset.id));
  });

  $("#history-feedback").addEventListener("click", (event) => {
    const button = event.target.closest("[data-rating]");
    if (!button) return;
    $$("#history-feedback [data-rating]").forEach((item) => item.classList.toggle("active", item === button));
    sendFeedback(store.historyRunId, Number(button.dataset.rating), $("#history-feedback-state"));
  });

  $("#eval-metric").addEventListener("change", (event) => {
    store.evalMetric = event.target.value;
    renderEvalChart();
  });

  $("#eval-table").addEventListener("click", (event) => {
    const row = event.target.closest("tr[data-id]");
    if (row) renderEvalDetail(Number(row.dataset.id));
  });

  $("#knowledge-reload").addEventListener("click", () => loadKnowledge());
  $("#knowledge-dry-run").addEventListener("click", () => refreshKnowledge(true));
  $("#knowledge-refresh").addEventListener("click", () => refreshKnowledge(false));
}

async function init() {
  bindEvents();
  if (!store.token) {
    showLogin();
    return;
  }
  try {
    await loadSession();
    showShell();
  } catch {
    clearTokens();
    showLogin();
  }
}

document.addEventListener("DOMContentLoaded", init);
