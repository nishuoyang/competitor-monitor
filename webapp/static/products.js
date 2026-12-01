// 产品页
// 当前展开的图表与 resize 监听：整页只保留一份。
// chart 必须声明在 if 块外 —— 否则无数值数据时 resize 回调会抛 ReferenceError。
let chart = null;
let chartResizeHandler = null;

async function loadProducts() {
  const seq = nextSeq();
  const { products } = await api("/api/products?active_only=false");
  if (isStale(seq)) return;
  document.getElementById("product-count").textContent = "（" + products.length + "）";
  const tbody = document.getElementById("products-tbody");
  tbody.innerHTML = products.length ? products.map(p => {
    // esc() 只用于 HTML 上下文；id 通过 data-pid + dataset 传递，
    // 绝不把 esc() 的结果拼进 onclick 的 JS 字符串参数（旧 XSS 面）。
    const pid = esc(p.product_id);
    return (
      '<tr>' +
      "<td>" + pid + "</td><td>" + esc(p.source) + "</td><td>" + esc(p.metric) + "</td>" +
      "<td>" + (p.active ? '<span class="badge ok">active</span>' : '<span class="badge info">paused</span>') + "</td>" +
      "<td>" +
      '<button class="btn" data-action="product-check" data-pid="' + pid + '">⚡ 巡检</button> ' +
      (p.active
        ? '<button class="btn" data-action="product-pause" data-pid="' + pid + '">暂停</button> '
        : '<button class="btn ok" data-action="product-resume" data-pid="' + pid + '">恢复</button> ') +
      '<button class="btn" data-action="product-detail" data-pid="' + pid + '">详情</button>' +
      "</td></tr>" +
      '<tr id="detail-' + pid + '" class="detail-row" hidden><td colspan="5">加载中…</td></tr>'
    );
  }).join("") : emptyState("还没有注册产品，点击右上角「＋ 注册产品」开始。", 5);
}

async function runCheck(pid, btn) {
  await withLoading(btn, async () => {
    await api("/api/products/check?product_id=" + encodeURIComponent(pid), { method: "POST" });
    toast("已提交巡检：" + pid, "ok");
  });
}

async function pauseProduct(pid) {
  try {
    await api("/api/products/pause?product_id=" + encodeURIComponent(pid), { method: "POST" });
    toast("已暂停：" + pid, "ok");
    await loadProducts();
  } catch (e) { toast("暂停失败：" + e.message + "，请重试", "error"); }
}

async function resumeProduct(pid) {
  try {
    await api("/api/products/resume?product_id=" + encodeURIComponent(pid), { method: "POST" });
    toast("已恢复：" + pid, "ok");
    await loadProducts();
  } catch (e) { toast("恢复失败：" + e.message + "，请重试", "error"); }
}

async function toggleDetail(pid) {
  // 先释放上一次展开的实例与监听，避免重复注册 resize 和图表内存泄漏。
  if (chartResizeHandler) {
    window.removeEventListener("resize", chartResizeHandler);
    chartResizeHandler = null;
  }
  if (chart) {
    chart.dispose();
    chart = null;
  }
  const row = document.getElementById("detail-" + pid);
  if (!row) return;
  if (!row.hidden) { row.hidden = true; return; }
  row.hidden = false;
  const box = row.firstElementChild;
  let s;
  try {
    s = await api("/api/products/series?product_id=" + encodeURIComponent(pid) + "&days=30");
  } catch (e) { box.textContent = "加载失败：" + e.message + "（点击详情可重试）"; return; }
  const numeric = (s.points || []).filter(pt => typeof pt.value === "number");
  const boxes = ['<div class="muted">metrics: ' + esc(s.metric) + " / 30 天</div>"];
  if (numeric.length >= 2) {
    boxes.push('<div id="chart-' + s.metric + '" style="height:220px"></div>');
  } else {
    const last = (s.points || []).slice(-3).reverse();
    boxes.push('<div class="muted">最近观测: ' +
      last.map(pt => fmtTime(pt.collected_at) + " → " + esc(pt.value)).join("；") + "</div>");
  }
  let alerts;
  try {
    alerts = await api("/api/alerts?days=30&product_id=" + encodeURIComponent(pid));
  } catch (e) {
    box.textContent = "告警加载失败：" + e.message;
    toast("告警加载失败：" + e.message, "error");
    return;
  }
  boxes.push('<h2>最近告警</h2><table class="table"><tbody>' +
    (alerts.alerts.length ? alerts.alerts.map(a =>
      "<tr><td>" + fmtTime(a.created_at) + "</td><td>" + esc(a.alert_type) + "</td><td>" +
      sevBadge(a.severity) + "</td><td>" + esc(a.detail) + "</td></tr>").join("")
      : emptyState("近 30 天无告警", 4)) + "</tbody></table>");
  box.innerHTML = boxes.join("");
  if (numeric.length >= 2) {
    chart = echarts.init(box.querySelector("[id^=chart-]"));
    const theme = chartTheme();
    chart.setOption({
      ...theme,
      tooltip: { ...theme.tooltip, trigger: "axis" },
      grid: { left: 4, right: 24, top: 18, bottom: 4, containLabel: true },
      xAxis: (() => {
        const axis = chartAxis({ type: "category", boundaryGap: false });
        axis.axisLabel.formatter = v => String(v).slice(5, 10);
        return axis;
      })(),
      yAxis: chartValueAxis({ type: "value" }),
      series: [{
        name: s.metric, type: "line", data: numeric.map(pt => [pt.collected_at.slice(0, 16).replace("T", " "), pt.value]),
        smooth: .28, showSymbol: false, symbolSize: 6, lineStyle: { width: 2 },
        areaStyle: chartArea("#2f5cf6", .14),
        markLine: s.baseline == null ? undefined : {
          data: [{ yAxis: s.baseline }],
          lineStyle: { type: "dashed", color: "#f79009", width: 1 },
          label: { formatter: "基线 " + s.baseline, color: "#b54708", fontSize: 11 },
        },
      }],
    });
    chartResizeHandler = () => chart.resize();
    window.addEventListener("resize", chartResizeHandler);
  }
}

document.addEventListener("click", e => {
  const btn = e.target.closest("[data-action]");
  if (!btn || !btn.dataset.action.startsWith("product-")) return;
  const pid = btn.dataset.pid;
  if (!pid) return;
  const action = btn.dataset.action;
  if (action === "product-check") runCheck(pid, btn).catch(err => toast("触发失败：" + err.message + "，请重试", "error"));
  else if (action === "product-pause") pauseProduct(pid);
  else if (action === "product-resume") resumeProduct(pid);
  else if (action === "product-detail") toggleDetail(pid).catch(err => toast("详情加载失败：" + err.message, "error"));
});

document.addEventListener("DOMContentLoaded", () => {
  loadProducts().catch(e => toast("产品加载失败：" + e.message + "，请刷新重试", "error"));
  document.getElementById("btn-new-product").addEventListener("click", () => {
    const f = document.getElementById("register-form");
    f.hidden = !f.hidden;
  });
  document.getElementById("btn-save-product").addEventListener("click", async () => {
    const argsRaw = document.getElementById("reg-args").value.trim();
    let args = null;
    if (argsRaw) {
      try { args = JSON.parse(argsRaw); }
      catch (e) { document.getElementById("reg-error").textContent = "args 不是合法 JSON"; return; }
    }
    try {
      await api("/api/products", {
        method: "POST",
        body: JSON.stringify({
          product_id: document.getElementById("reg-id").value.trim(),
          source: document.getElementById("reg-source").value,
          metric: document.getElementById("reg-metric").value.trim(),
          args: args,
        }),
      });
      toast("产品已注册", "ok");
      await loadProducts();
      document.getElementById("register-form").hidden = true;
    } catch (e) { document.getElementById("reg-error").textContent = e.message; }
  });
});
