// 告警页
async function loadPending() {
  const d = await api("/api/hitl/pending");
  const section = document.getElementById("hitl-section");
  section.hidden = d.pending.length === 0;
  section.innerHTML = "<b>待确认（" + d.pending.length + "）</b>" + pendingHtml(d.pending);
}

async function loadAlerts() {
  const q = new URLSearchParams({ days: document.getElementById("filter-days").value });
  const sev = document.getElementById("filter-severity").value;
  const pid = document.getElementById("filter-product").value.trim();
  if (sev) q.set("severity", sev);
  if (pid) q.set("product_id", pid);
  const d = await api("/api/alerts?" + q);
  document.getElementById("alerts-tbody").innerHTML = (d.alerts || []).map(a => {
    const notif = (a.notifications || []).map(n =>
      '<span class="badge ' + (n.success ? "ok" : "err") + '">' + esc(n.channel) + (n.success ? " ✓" : " ✗") + "</span>"
    ).join(" ") || '<span class="muted">未通知</span>';
    return "<tr><td>" + fmtTime(a.created_at) + "</td><td>" + esc(a.product_id) + "</td><td>" +
      esc(a.alert_type) + "</td><td>" + sevBadge(a.severity) + "</td><td>" + esc(a.detail) + "</td><td>" + notif + "</td></tr>";
  }).join("");
}

document.addEventListener("DOMContentLoaded", () => {
  loadPending().catch(e => console.error(e));
  loadAlerts().catch(e => console.error(e));
  document.getElementById("btn-refresh-alerts").addEventListener("click", () => {
    loadAlerts().catch(e => alert(e.message));
  });
  setInterval(() => loadPending().catch(() => {}), 10000);
});
