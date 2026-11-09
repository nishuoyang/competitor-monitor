// 通知页
async function loadNotifications() {
  const seq = nextSeq();
  const d = await api("/api/notifications?days=7");
  if (isStale(seq)) return;
  const s = d.summary;
  document.getElementById("notify-rate").textContent =
    s.success_rate == null ? "暂无" : (s.success_rate * 100).toFixed(1) + "%";
  document.getElementById("notify-count").textContent = s.successful + " / " + (s.total_attempts - s.successful);
  document.getElementById("notify-channels").textContent =
    Object.keys(s.by_channel || {}).map(c => c + " " + s.by_channel[c].sent + "✓" + s.by_channel[c].failed + "✗").join("，") || "暂无";
  const rows = d.logs || [];
  document.getElementById("notifications-tbody").innerHTML = rows.length
    ? rows.map(l =>
      "<tr><td>" + fmtTime(l.sent_at) + "</td><td>" + esc(l.product_id) + "</td><td>" + esc(l.channel) + "</td><td>" +
      '<span class="badge ' + (l.success ? "ok" : "err") + '">' + (l.success ? "✓ 已发送" : "✗ " + esc(l.error || "失败")) + "</span></td><td>" +
      esc((l.message || "").slice(0, 80)) + "</td></tr>").join("")
    : emptyState("近 7 天没有通知记录", 5);
}

document.addEventListener("DOMContentLoaded", () => {
  loadNotifications().catch(e => {
    document.getElementById("notifications-tbody").innerHTML = emptyState("加载失败，请刷新页面重试", 5);
    toast("通知记录加载失败：" + e.message + "，请重试", "error");
  });
});
