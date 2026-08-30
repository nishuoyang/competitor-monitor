// 产品页
async function loadProducts() {
  const { products } = await api("/api/products?active_only=false");
  document.getElementById("product-count").textContent = "（" + products.length + "）";
  document.getElementById("products-tbody").innerHTML = products.map(p => {
    const pid = esc(p.product_id);
    return (
      '<tr>' +
      "<td>" + pid + "</td><td>" + esc(p.source) + "</td><td>" + esc(p.metric) + "</td>" +
      "<td>" + (p.active ? '<span class="badge ok">active</span>' : '<span class="badge info">paused</span>') + "</td>" +
      "<td>" +
      '<button class="btn" onclick="runCheck(\'' + pid + "', this)\">⚡ 巡检</button> " +
      (p.active
        ? '<button class="btn" onclick="pauseProduct(\'' + pid + "')\">暂停</button> "
        : '<button class="btn ok" onclick="resumeProduct(\'' + pid + "')\">恢复</button> ") +
      '<button class="btn" onclick="toggleDetail(\'' + pid + "')\">详情</button>" +
      "</td></tr>" +
      '<tr id="detail-' + pid + '" class="detail-row" hidden><td colspan="5">加载中…</td></tr>'
    );
  }).join("");
}

async function runCheck(pid, btn) {
  btn.disabled = true;
  try {
    await api("/api/products/check?product_id=" + encodeURIComponent(pid), { method: "POST" });
    btn.textContent = "已提交";
  } catch (e) { alert("触发失败: " + e.message); }
  setTimeout(() => { btn.disabled = false; btn.textContent = "⚡ 巡检"; }, 3000);
}

async function pauseProduct(pid) {
  await api("/api/products/pause?product_id=" + encodeURIComponent(pid), { method: "POST" });
  location.reload();
}

async function resumeProduct(pid) {
  await api("/api/products/resume?product_id=" + encodeURIComponent(pid), { method: "POST" });
  location.reload();
}

async function toggleDetail(pid) {
  const row = document.getElementById("detail-" + pid);
  if (!row.hidden) { row.hidden = true; return; }
  row.hidden = false;
  const box = row.firstElementChild;
  let s;
  try {
    s = await api("/api/products/series?product_id=" + encodeURIComponent(pid) + "&days=30");
  } catch (e) { box.textContent = "加载失败: " + e.message; return; }
  const numeric = (s.points || []).filter(pt => typeof pt.value === "number");
  const boxes = ['<div class="muted">metrics: ' + esc(s.metric) + " / 30 天</div>"];
  if (numeric.length >= 2) {
    boxes.push('<div id="chart-' + s.metric + '" style="height:220px"></div>');
  } else {
    const last = (s.points || []).slice(-3).reverse();
    boxes.push('<div class="muted">最近观测: ' +
      last.map(pt => fmtTime(pt.collected_at) + " → " + esc(pt.value)).join("；") + "</div>");
  }
  const alerts = await api("/api/alerts?days=30&product_id=" + encodeURIComponent(pid));
  boxes.push('<h2 style="margin:10px 0 6px;font-size:13px">最近告警</h2><table class="table"><tbody>' +
    (alerts.alerts.length ? alerts.alerts.map(a =>
      "<tr><td>" + fmtTime(a.created_at) + "</td><td>" + esc(a.alert_type) + "</td><td>" +
      sevBadge(a.severity) + "</td><td>" + esc(a.detail) + "</td></tr>").join("")
      : '<tr><td colspan="4" class="muted">无告警</td></tr>') + "</tbody></table>");
  box.innerHTML = boxes.join("");
  if (numeric.length >= 2) {
    const chart = echarts.init(box.querySelector("[id^=chart-]"));
    chart.setOption({
      tooltip: { trigger: "axis" },
      grid: { left: 50, right: 20, top: 16, bottom: 24 },
      xAxis: { type: "category" },
      yAxis: { type: "value" },
      series: [{
        name: s.metric, type: "line", data: numeric.map(pt => [pt.collected_at.slice(0, 16), pt.value]),
        markLine: s.baseline == null ? undefined : { data: [{ yAxis: s.baseline }], lineStyle: { type: "dashed" }, label: { formatter: "基线 " + s.baseline } },
      }],
    });
  }
  const onResize = () => chart && chart.resize();
  window.addEventListener("resize", onResize);
}

document.addEventListener("DOMContentLoaded", () => {
  loadProducts().catch(e => console.error(e));
  document.getElementById("btn-new-product").addEventListener("click", () => {
    const f = document.getElementById("register-form");
    f.hidden = !f.hidden;
  });
  document.getElementById("btn-save-product").addEventListener("click", async () => {
    const argsRaw = document.getElementById("reg-args").value.trim();
    let args = null;
    if (argsRaw) {
      try { args = JSON.parse(argsRaw); } catch (e) { document.getElementById("reg-error").textContent = "args 不是合法 JSON"; return; }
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
      location.reload();
    } catch (e) { document.getElementById("reg-error").textContent = e.message; }
  });
});
