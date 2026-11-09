// 告警页
async function loadPending() {
  await pollHitl();  // 决策卡由 app.js 统一渲染（含倒计时 / 影响面 / 超时后果）
}

async function loadAlerts() {
  const seq = nextSeq();
  const q = new URLSearchParams({ days: document.getElementById("filter-days").value });
  const sev = document.getElementById("filter-severity").value;
  const pid = document.getElementById("filter-product").value.trim();
  if (sev) q.set("severity", sev);
  if (pid) q.set("product_id", pid);
  const d = await api("/api/alerts?" + q);
  if (isStale(seq)) return;
  const rows = d.alerts || [];
  document.getElementById("alerts-tbody").innerHTML = rows.length
    ? rows.map(a => {
      const notif = (a.notifications || []).map(n =>
        '<span class="badge ' + (n.success ? "ok" : "err") + '">' + esc(n.channel) + (n.success ? " ✓" : " ✗") + "</span>"
      ).join(" ") || '<span class="muted">未通知</span>';
      return "<tr><td>" + fmtTime(a.created_at) + "</td><td>" + esc(a.product_id) + "</td><td>" +
        esc(a.alert_type) + "</td><td>" + sevBadge(a.severity) + "</td><td>" + esc(a.detail) + "</td><td>" + notif + "</td></tr>";
    }).join("")
    : emptyState("该筛选条件下没有告警", 6);
}

document.addEventListener("DOMContentLoaded", () => {
  loadPending().catch(() => {});
  loadAlerts().catch(e => {
    document.getElementById("alerts-tbody").innerHTML = emptyState("加载失败，请点击「刷新」重试", 6);
    toast("告警加载失败：" + e.message + "，请重试", "error");
  });
  document.getElementById("btn-refresh-alerts").addEventListener("click", () => {
    loadAlerts().catch(e => toast("刷新失败：" + e.message + "，请重试", "error"));
  });
});
