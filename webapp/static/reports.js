// 报告页：列表 → 差异视图 → sandbox iframe 预览
let reportsCache = [];

function reportRow(r) {
  return '<tr data-report-id="' + esc(r.id) + '" tabindex="0" role="button">' +
    "<td>" + esc(r.generated_at || r.created_at) + "</td>" +
    '<td><span class="badge info">' + esc(r.format) + "</span></td>" +
    "<td>" + esc(r.scope || "例行巡检") + "</td>" +
    "<td>" + r.check_count + "</td>" +
    "<td>" + r.alert_count + "</td></tr>";
}

function diffHtml(diff, previous) {
  if (!previous) return '<div class="muted">这是第一份报告，暂无可对比的上次结果。</div>';
  const delta = diff.alert_count_delta;
  const tone = delta > 0 ? "critical" : (delta < 0 ? "ok" : "info");
  let html = '<div class="diff-summary">相对上次（' + esc(previous.generated_at || previous.created_at) + "）：" +
    '<span class="badge ' + tone + '">告警 ' + (delta > 0 ? "+" : "") + delta + "</span> " +
    '<span class="badge info">检查项 ' + (diff.check_count_delta > 0 ? "+" : "") + diff.check_count_delta + "</span></div>";
  html += "<h3>新增告警</h3><ul>" +
    ((diff.new_alerts || []).map(a => "<li>" + sevBadge(a.severity) + " " +
      esc(a.product_id) + " — " + esc(a.detail) + "</li>").join("") || '<li class="muted">无</li>') + "</ul>";
  html += "<h3>已消失告警</h3><ul>" +
    ((diff.resolved_alerts || []).map(a => "<li>" + esc(a.product_id) + " — " +
      esc(a.detail) + "</li>").join("") || '<li class="muted">无</li>') + "</ul>";
  return html;
}

async function loadReports() {
  const seq = nextSeq();
  const d = await api("/api/reports");
  if (isStale(seq)) return;  // 竞态保护：丢弃过期响应
  reportsCache = d.reports || [];
  document.getElementById("report-count").textContent = "（" + d.count + "）";
  const tbody = document.getElementById("reports-tbody");
  tbody.innerHTML = reportsCache.length
    ? reportsCache.map(reportRow).join("")
    : emptyState("还没有报告。触发一次巡检后即可在此查看。", 5);
}

async function showReport(reportId) {
  const seq = nextSeq();
  const d = await api("/api/reports/" + encodeURIComponent(reportId));
  if (isStale(seq)) return;
  document.getElementById("report-detail-title").textContent =
    d.report.id + " · " + (d.report.format === "html" ? "HTML" : "Markdown");
  document.getElementById("report-diff").innerHTML = diffHtml(d.diff, d.previous);
  const frame = document.getElementById("report-preview");
  frame.src = "/api/reports/" + encodeURIComponent(reportId) + "/raw";
}

document.addEventListener("DOMContentLoaded", () => {
  loadReports().catch(e => { toast("报告加载失败：" + e.message, "error"); });
  document.getElementById("btn-refresh-reports").addEventListener("click", () => {
    loadReports().catch(e => toast("刷新失败：" + e.message, "error"));
  });
  document.getElementById("reports-tbody").addEventListener("click", e => {
    const row = e.target.closest("[data-report-id]");
    if (row) showReport(row.dataset.reportId).catch(err => toast("预览失败：" + err.message, "error"));
  });
  document.getElementById("reports-tbody").addEventListener("keydown", e => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const row = e.target.closest("[data-report-id]");
    if (row) { e.preventDefault(); showReport(row.dataset.reportId).catch(err => toast("预览失败：" + err.message, "error")); }
  });
});
