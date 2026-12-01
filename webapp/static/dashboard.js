// 概览页
let overviewChart = null;

function showKpiError(message) {
  ["kpi-products", "kpi-alerts", "kpi-pending", "kpi-notify"].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.textContent = "错误";
  });
  const retry = document.getElementById("btn-retry-overview");
  if (retry) retry.hidden = false;
  toast("概览加载失败：" + message + "，请点击「重试」", "error");
}

async function loadOverview() {
  const seq = nextSeq();
  const d = await api("/api/overview");
  if (isStale(seq)) return;  // 竞态保护
  document.getElementById("kpi-products").textContent = d.active_products;
  document.getElementById("kpi-alerts").textContent = d.today_alerts;
  document.getElementById("kpi-pending").textContent = d.pending_count;
  const n = d.notification_7d;
  document.getElementById("kpi-notify").textContent =
    n.success_rate == null ? "暂无" : (n.success_rate * 100).toFixed(1) + "%";
  const retry = document.getElementById("btn-retry-overview");
  if (retry) retry.hidden = true;
  const alerts = d.recent_alerts || [];
  document.getElementById("recent-alerts").innerHTML = alerts.length
    ? alerts.map(a =>
      "<tr><td>" + fmtTime(a.created_at) + "</td><td>" + esc(a.product_id) + "</td><td>" +
      esc(a.alert_type) + "</td><td>" + sevBadge(a.severity) + "</td><td>" + esc(a.detail) + "</td></tr>"
    ).join("")
    : emptyState("近 7 天没有告警", 5);
  renderChecks(d.recent_checks);
}

function checkResult(c) {
  if (c.collection_ok === false) return '<span class="badge critical">采集失败</span>';
  if (c.success === false) return '<span class="badge critical">异常</span>';
  if (c.collection_ok === true) return '<span class="badge info">正常</span>';
  return '<span class="badge warning">未判定</span>';
}

function renderChecks(checks) {
  const rows = checks || [];
  document.getElementById("recent-checks").innerHTML = rows.length
    ? rows.map(c =>
      "<tr><td>" + fmtTime(c.created_at) + "</td><td>" + esc(c.product_id || "-") +
      "</td><td>" + checkResult(c) + "</td><td>" + (c.latency_ms || 0) + " ms</td><td>" +
      esc(c.error_summary || c.error || "") + "</td></tr>"
    ).join("")
    : emptyState("还没有巡检记录，点击「立即巡检全部」开始。", 5);
}

async function loadChart() {
  const box = document.getElementById("chart-overview");
  const { products } = await api("/api/products?active_only=false");
  const series = [];
  for (const p of products) {
    try {
      const s = await api("/api/products/series?product_id=" + encodeURIComponent(p.product_id) + "&days=7");
      const pts = (s.points || []).filter(pt => typeof pt.value === "number");
      if (pts.length < 2) continue;
      series.push({ name: p.product_id, type: "line", data: pts.map(pt => [pt.collected_at.slice(0, 16).replace("T", " "), pt.value]) });
    } catch (e) { /* 单个产品失败不影响整体 */ }
  }
  // 数据不足时不留一块空白坐标系，改为有信息量的空态
  if (!series.length) {
    box.classList.add("is-empty");
    box.innerHTML =
      '<div class="chart-empty">' +
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
      '<path d="M4 19V5"/><path d="M4 19h16"/><path d="m7.5 14.5 3.5-4 3 2.5 4-5"/></svg>' +
      "<b>近 7 天暂无趋势数据</b>" +
      "<span>同一产品积累 2 个以上采集点后，这里会自动绘出指标曲线。</span>" +
      "</div>";
    return;
  }
  overviewChart = echarts.init(box);
  const theme = chartTheme();
  overviewChart.setOption({
    ...theme,
    title: {
      text: "指标总览（近 7 天）",
      left: 0,
      top: 0,
      textStyle: { fontSize: 13.5, fontWeight: 600, color: "#101828", fontFamily: CHART_FONT },
    },
    tooltip: {
      ...theme.tooltip,
      trigger: "axis",
      axisPointer: { lineStyle: { color: "#c8d7ff", width: 1 } },
    },
    legend: {
      top: 0,
      right: 0,
      type: "scroll",
      icon: "roundRect",
      itemWidth: 8,
      itemHeight: 8,
      itemGap: 14,
      textStyle: { color: "#667085", fontSize: 11, fontFamily: CHART_FONT },
    },
    grid: { left: 4, right: 24, top: 48, bottom: 4, containLabel: true },
    xAxis: (() => {
      const axis = chartAxis({ type: "category", boundaryGap: false });
      axis.axisLabel.formatter = v => String(v).slice(5, 10);  // 轴上只留"月-日"，完整时间交给 tooltip
      return axis;
    })(),
    yAxis: chartValueAxis({ type: "value" }),
    series: series.map(s => ({
      ...s,
      smooth: .28,
      showSymbol: false,
      symbolSize: 6,
      lineStyle: { width: 2 },
      emphasis: { focus: "series" },
    })),
  }, true);
}

document.addEventListener("DOMContentLoaded", () => {
  loadOverview().catch(e => showKpiError(e.message));
  loadChart().catch(e => toast("图表加载失败：" + e.message + "，请刷新重试", "error"));
  const retry = document.getElementById("btn-retry-overview");
  if (retry) retry.addEventListener("click", () => {
    loadOverview().catch(e => showKpiError(e.message));
  });
  document.getElementById("btn-check-all").addEventListener("click", async () => {
    const btn = document.getElementById("btn-check-all");
    await withLoading(btn, async () => {
      try {
        const r = await api("/api/check-all", { method: "POST" });
        toast("已提交 " + r.submitted + " 个巡检", "ok");
        for (let i = 0; i < 40; i++) {
          await new Promise(res => setTimeout(res, 3000));
          const d = await api("/api/overview");
          renderChecks(d.recent_checks);
          if (!d.running) break;
        }
      } catch (e) { toast("触发失败：" + e.message + "，请重试", "error"); }
    });
  });
  window.addEventListener("resize", () => overviewChart && overviewChart.resize());
});
