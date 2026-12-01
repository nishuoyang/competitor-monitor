// 公共层：请求封装 / 设计原语 / HITL 决策状态机
// 保持无构建（原生脚本 + mtime 版本戳）；所有交互走事件委托，不用内联 onclick。

let requestSeq = 0;
function nextSeq() { return ++requestSeq; }
function isStale(seq) { return seq < requestSeq; }

const API_TIMEOUT_MS = 10000;

async function api(path, opts = {}, timeoutMs = API_TIMEOUT_MS) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(path, {
      ...opts,
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
      signal: controller.signal,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || res.status + " " + res.statusText);
    return data;
  } catch (e) {
    if (e.name === "AbortError") throw new Error("请求超时，请重试");
    throw e;
  } finally {
    clearTimeout(timer);
  }
}

// --- 上下文相关转义 -------------------------------------------------------
// esc() 只用于 HTML 文本/属性。JS 字符串上下文一律改用 data-* + dataset，
// 避免 HTML 实体先被解码回引号而拼出可执行代码（products.js 的旧 XSS 面）。
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function fmtTime(iso) { return (iso || "").replace("T", " ").slice(0, 16); }
function sevBadge(s) {
  const m = { critical: "critical", warning: "warning", info: "info" };
  return '<span class="badge ' + (m[s] || "info") + '">' + esc(s) + "</span>";
}

// --- 图表统一视觉 ---------------------------------------------------------
// ECharts 读不到 CSS 变量，这里显式对齐 app.css 的设计 token。
const CHART_FONT = '"Inter","Segoe UI Variable Text","Segoe UI",system-ui,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif';

function chartTheme() {
  return {
    color: ["#2f5cf6", "#12b3a4", "#f79009", "#7a5af8", "#d92d20", "#0ba5ec", "#475467"],
    textStyle: { fontFamily: CHART_FONT, color: "#667085" },
    tooltip: {
      backgroundColor: "rgba(255,255,255,.98)",
      borderColor: "#e6e9ef",
      borderWidth: 1,
      padding: [8, 11],
      textStyle: { color: "#101828", fontSize: 12, fontFamily: CHART_FONT },
      extraCssText: "border-radius:10px;box-shadow:0 16px 40px -12px rgba(16,24,40,.22);",
    },
  };
}

function chartAxis(extra) {
  return Object.assign({
    axisLine: { lineStyle: { color: "#e6e9ef" } },
    axisTick: { show: false },
    axisLabel: { color: "#6b7789", fontSize: 11, fontFamily: CHART_FONT },
    splitLine: { show: false },
  }, extra || {});
}

function chartValueAxis(extra) {
  return chartAxis(Object.assign({
    splitLine: { show: true, lineStyle: { color: "#eef1f6", type: "dashed" } },
  }, extra || {}));
}

function chartArea(hex, alphaTop) {
  const n = parseInt(String(hex).replace("#", ""), 16);
  const rgba = a => "rgba(" + ((n >> 16) & 255) + "," + ((n >> 8) & 255) + "," + (n & 255) + "," + a + ")";
  return {
    color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
      { offset: 0, color: rgba(alphaTop == null ? .18 : alphaTop) },
      { offset: 1, color: rgba(0) },
    ]),
  };
}

function toast(message, kind = "info") {
  const root = document.getElementById("toast-root");
  if (!root) return;
  const el = document.createElement("div");
  el.className = "toast toast-" + kind;
  el.setAttribute("role", "status");
  el.textContent = message;   // textContent：绝不拼 HTML
  root.appendChild(el);
  setTimeout(() => {
    el.classList.add("toast-out");
    setTimeout(() => el.remove(), 220);
  }, 4200);
}

function emptyState(text, colspan = 1) {
  return '<tr class="empty-row"><td colspan="' + Number(colspan) + '"><div class="empty-state">' +
    esc(text) + "</div></td></tr>";
}

async function withLoading(btn, fn) {
  const label = btn.textContent;
  btn.disabled = true;
  btn.setAttribute("aria-busy", "true");
  try { return await fn(); }
  finally {
    btn.disabled = false;
    btn.removeAttribute("aria-busy");
    btn.textContent = label;
  }
}

// --- HITL 决策卡 ----------------------------------------------------------
function explanationHtml(exp) {
  if (!exp) return "";
  const facts = (exp.facts || []).filter(f => f && f.text);
  let html = "";
  if (facts.length) {
    html += '<div class="pending-facts"><b>🔍 事实</b><ul>' +
      facts.map(f => "<li>" + esc(f.text) + "</li>").join("") + "</ul></div>";
  }
  if (exp.inference) {
    html += '<div class="pending-inference"><b>💡 推断（未经证实）</b><div>' +
      esc(exp.inference) + "</div></div>";
  }
  return html;
}

function countdownText(deadline) {
  const ms = new Date(deadline).getTime() - Date.now();
  if (Number.isNaN(ms)) return "—";
  if (ms <= 0) return "已超时（将自动拒绝）";
  const m = Math.floor(ms / 60000);
  const s = Math.floor((ms % 60000) / 1000);
  return m + " 分 " + String(s).padStart(2, "0") + " 秒";
}

function updateCountdowns() {
  document.querySelectorAll("[data-deadline]").forEach(el => {
    el.textContent = "倒计时 " + countdownText(el.dataset.deadline);
  });
}

function pendingHtml(pendings) {
  return (pendings || []).map(p => {
    const impact = p.impact || {};
    const alerts = p.alerts || [];
    const items = alerts.map(a => {
      const aid = esc(a.alert_id ?? "");
      return '<div class="decision-item" data-alert-id="' + aid + '">' +
        '<div class="decision-item-head"><b>' + esc(a.product_id) + "</b> " + sevBadge(a.severity) + "</div>" +
        '<div class="decision-detail">' + esc(a.detail) + "</div>" + explanationHtml(a.explanation) +
        '<div class="decision-actions">' +
          '<button class="btn ok" data-action="hitl-pick" data-verdict="approve" data-token="' + esc(p.token) + '" data-alert-id="' + aid + '">批准</button>' +
          '<button class="btn danger" data-action="hitl-pick" data-verdict="reject" data-token="' + esc(p.token) + '" data-alert-id="' + aid + '">拒绝</button>' +
        "</div></div>";
    }).join("");
    const consequence = p.timeout_consequence ||
      ("超过 " + (p.timeout_minutes || 30) + " 分钟未确认将自动拒绝并留痕");
    return '<div class="decision-card" data-token="' + esc(p.token) + '">' +
      '<div class="decision-card-head"><b>待确认 #' + esc(String(p.token).slice(0, 8)) + "</b>" +
        '<span class="countdown" data-deadline="' + esc(p.deadline) + '">倒计时 ' + countdownText(p.deadline) + "</span></div>" +
      '<div class="muted">影响面：' + (impact.critical_count ?? alerts.length) + " 条 critical，共 " +
        (impact.total_count ?? alerts.length) + " 条告警；涉及 " +
        esc((impact.products || []).join("、") || "-") + "</div>" +
      '<div class="decision-note">超时后果：' + esc(consequence) +
        " 未选择的 critical 默认拒绝；同批 warning / info 不受影响。</div>" +
      '<div class="decision-list">' + items + "</div>" +
      '<div class="decision-card-actions">' +
        '<button class="btn" data-action="hitl-all" data-verdict="approve" data-token="' + esc(p.token) + '">全部批准</button>' +
        '<button class="btn" data-action="hitl-all" data-verdict="reject" data-token="' + esc(p.token) + '">全部拒绝</button>' +
        '<button class="btn primary" data-action="hitl-submit" data-token="' + esc(p.token) + '">提交决策</button>' +
      "</div>" +
      '<div class="decision-status" role="status"></div>' +
    "</div>";
  }).join("");
}

function applyVerdictToAll(card, verdict) {
  card.querySelectorAll('[data-action="hitl-pick"]').forEach(b => {
    b.classList.toggle("selected", b.dataset.verdict === verdict);
  });
}

async function decideHitl(token, cardEl) {
  const status = cardEl ? cardEl.querySelector(".decision-status") : null;
  if (status) status.textContent = "正在提交决策…";
  const picks = {};
  if (cardEl) {
    cardEl.querySelectorAll('[data-action="hitl-pick"].selected').forEach(b => {
      if (b.dataset.alertId) picks[String(b.dataset.alertId)] = b.dataset.verdict;
    });
  }
  // 安全默认：整批按 reject 处理，只有显式选中的告警走自己的 verdict。
  const body = { decision: "reject", decided_by: "web" };
  if (Object.keys(picks).length) body.alert_decisions = picks;
  try {
    const r = await api("/api/hitl/" + encodeURIComponent(token) + "/decision", {
      method: "POST",
      body: JSON.stringify(body),
    });
    if (cardEl) {
      cardEl.classList.add("decision-resolved");
      cardEl.querySelectorAll("button[data-action]").forEach(b => { b.disabled = true; });
      if (status) status.textContent = "决策已记录 · " + (r.final_answer || "完成");
    }
    toast("决策已提交并写入审计", "ok");
    await pollHitl();
  } catch (e) {
    if (status) status.textContent = "提交失败：" + e.message;
    toast("决策失败：" + e.message + "，请重试", "error");
  }
}

async function pollHitl() {
  const seq = nextSeq();
  try {
    const d = await api("/api/hitl/pending");
    if (isStale(seq)) return;   // 竞态保护：丢弃过期轮询响应
    const badge = document.getElementById("hitl-badge");
    if (badge) {
      badge.hidden = d.pending.length === 0;
      badge.textContent = "⚠️ " + d.pending.length + " 条待确认";
    }
    ["pending-banner", "hitl-section"].forEach(id => {
      const box = document.getElementById(id);
      if (!box) return;
      box.hidden = d.pending.length === 0;
      box.innerHTML = pendingHtml(d.pending);
    });
  } catch (e) {
    const badge = document.getElementById("hitl-badge");
    if (badge) { badge.hidden = false; badge.textContent = "⚠️ 状态获取失败"; }
  }
}

document.addEventListener("click", e => {
  const btn = e.target.closest("[data-action]");
  if (!btn || !btn.dataset.action.startsWith("hitl-")) return;
  const action = btn.dataset.action;
  const card = btn.closest(".decision-card");
  if (action === "hitl-pick" && card) {
    const id = btn.dataset.alertId;
    card.querySelectorAll('[data-action="hitl-pick"]').forEach(b => {
      if (b.dataset.alertId === id) b.classList.toggle("selected", b === btn);
    });
  } else if (action === "hitl-all" && card) {
    applyVerdictToAll(card, btn.dataset.verdict);
  } else if (action === "hitl-submit" && card) {
    decideHitl(btn.dataset.token, card).catch(err => toast("操作失败：" + err.message, "error"));
  }
});

document.addEventListener("DOMContentLoaded", () => {
  pollHitl();
  setInterval(pollHitl, 10000);
  setInterval(updateCountdowns, 1000);
});
