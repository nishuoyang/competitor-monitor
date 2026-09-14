// 概览页
let overviewChart = null;

async function loadOverview() {
  const d = await api("/api/overview");
  document.getElementById("kpi-products").textContent = d.active_products;
  document.getElementById("kpi-alerts").textContent = d.today_alerts;
  document.getElementById("kpi-pending").textContent = d.pending_count;
  const n = d.notification_7d;
  document.getElementById("kpi-notify").textContent =
    n.success_rate == null ? "暂无" : (n.success_rate * 100).toFixed(1) + "%";
  const banner = document.getElementById("pending-banner");
  banner.hidden = d.pending_count === 0;
  banner.innerHTML = pendingHtml(d.pending);
  document.getElementById("recent-alerts").innerHTML = (d.recent_alerts || []).map(a =>
    "<tr><td>" + fmtTime(a.created_at) + "</td><td>" + esc(a.product_id) + "</td><td>" +
    esc(a.alert_type) + "</td><td>" + sevBadge(a.severity) + "</td><td>" + esc(a.detail) + "</td></tr>"
  ).join("");
  renderChecks(d.recent_checks);
}

function checkResult(c) {
  if (c.collection_ok === false) return '<span class="badge critical">采集失败</span>';
  if (c.success === false) return '<span class="badge critical">异常</span>';
  if (c.collection_ok === true) return '<span class="badge info">正常</span>';
  return '<span class="badge warning">未判定</span>';
}

function renderChecks(checks) {
  document.getElementById("recent-checks").innerHTML = (checks || []).map(c =>
    "<tr><td>" + fmtTime(c.created_at) + "</td><td>" + esc(c.product_id || "-") +
    "</td><td>" + checkResult(c) + "</td><td>" + (c.latency_ms || 0) + " ms</td><td>" +
    esc(c.error_summary || c.error || "") + "</td></tr>"
  ).join("");
}

async function loadChart() {
  overviewChart = echarts.init(document.getElementById("chart-overview"));
  const { products } = await api("/api/products?active_only=false");
  const series = [];
  for (const p of products) {
    try {
      const s = await api("/api/products/series?product_id=" + encodeURIComponent(p.product_id) + "&days=7");
      const pts = (s.points || []).filter(pt => typeof pt.value === "number");
      if (pts.length < 2) continue;
      series.push({ name: p.product_id, type: "line", data: pts.map(pt => [pt.collected_at.slice(0, 16), pt.value]) });
    } catch (e) { /* 单个产品失败不影响整体 */ }
  }
  overviewChart.setOption({
    title: { text: "指标总览（近 7 天）", textStyle: { fontSize: 14 } },
    tooltip: { trigger: "axis" },
    legend: { top: 0, type: "scroll" },
    grid: { left: 50, right: 20, top: 36, bottom: 24 },
    xAxis: { type: "category" },
    yAxis: { type: "value" },
    series: series,
  }, true);
}

document.addEventListener("DOMContentLoaded", () => {
  loadOverview().catch(e => console.error(e));
  loadChart().catch(e => console.error(e));
  document.getElementById("btn-check-all").addEventListener("click", async () => {
    const btn = document.getElementById("btn-check-all");
    btn.disabled = true;
    try {
      const r = await api("/api/check-all", { method: "POST" });
      btn.textContent = "已提交 " + r.submitted + " 个巡检";
      // 巡检在后台线程池里跑，轮询到 running 归零再刷新面板
      for (let i = 0; i < 40; i++) {
        await new Promise(res => setTimeout(res, 3000));
        const d = await api("/api/overview");
        renderChecks(d.recent_checks);
        if (!d.running) break;
      }
    } catch (e) { alert("触发失败: " + e.message); }
    btn.disabled = false;
    btn.textContent = "⚡ 立即巡检全部";
  });
  window.addEventListener("resize", () => overviewChart && overviewChart.resize());
});
