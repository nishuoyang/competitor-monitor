// 公共：API 封装 / 工具函数 / HITL 轮询
async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || res.status + " " + res.statusText);
  return data;
}
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function fmtTime(iso) { return (iso || "").replace("T", " ").slice(0, 16); }
function sevBadge(s) {
  const m = { critical: "critical", warning: "warning", info: "info" };
  return '<span class="badge ' + (m[s] || "info") + '">' + esc(s) + "</span>";
}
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
function pendingHtml(pendings) {
  return (pendings || []).map(p =>
    p.alerts.map(a =>
      '<div class="pending-item">⚠️ <b>' + esc(a.product_id) + "</b> " + sevBadge(a.severity) +
      " " + esc(a.detail) + explanationHtml(a.explanation) +
      ' <button class="btn ok" onclick="decideHitl(\'' + p.token + '\',\'approve\')">approve</button>' +
      ' <button class="btn danger" onclick="decideHitl(\'' + p.token + '\',\'reject\')">reject</button></div>'
    ).join("")
  ).join("");
}
async function decideHitl(token, decision) {
  try {
    await api("/api/hitl/" + encodeURIComponent(token) + "/decision", {
      method: "POST",
      body: JSON.stringify({ decision: decision }),
    });
    location.reload();
  } catch (e) { alert("操作失败: " + e.message); }
}
async function pollHitl() {
  try {
    const d = await api("/api/hitl/pending");
    const badge = document.getElementById("hitl-badge");
    if (badge) {
      badge.hidden = d.pending.length === 0;
      badge.textContent = "⚠️ " + d.pending.length + " 条待确认";
    }
  } catch (e) { /* 服务未就绪时静默 */ }
}
document.addEventListener("DOMContentLoaded", () => { pollHitl(); setInterval(pollHitl, 10000); });
