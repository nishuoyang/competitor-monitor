(() => {
  let appstoreWindow = "1h";
  let appstoreRequestId = 0;
  let appstorePolling = false;
  let appstoreObserver = null;

  const appstoreCards = new Map();
  const appstoreCharts = new Map();
  const appstorePending = new Map();
  const appstoreObservedCards = new Set();

  function appIdOf(app) {
    return String(app && app.app_id != null ? app.app_id : "");
  }

  function finiteNumber(value) {
    if (value == null || value === "") return null;
    const number = Number(value);
    return Number.isFinite(number) ? number : null;
  }

  function safeImageUrl(value) {
    if (!value) return "";
    try {
      const url = new URL(String(value), window.location.origin);
      return url.protocol === "http:" || url.protocol === "https:" ? url.href : "";
    } catch (error) {
      return "";
    }
  }

  function formatTimestamp(value, includeDate = false, multiline = false) {
    if (!value) return "";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "";
    const pad = number => String(number).padStart(2, "0");
    const time = pad(date.getHours()) + ":" + pad(date.getMinutes());
    if (!includeDate) return time;
    const day = pad(date.getMonth() + 1) + "-" + pad(date.getDate());
    return day + (multiline ? "\n" : " ") + time;
  }

  function validPoints(app) {
    const points = Array.isArray(app && app.points) ? app.points : [];
    return points
      .map(point => ({
        t: point && point.t,
        rating: finiteNumber(point && point.rating),
      }))
      .filter(point => point.rating != null);
  }

  function setAppstoreStatus(message, isError = false) {
    const status = document.getElementById("appstore-status");
    if (!status) return;
    status.textContent = message;
    status.classList.toggle("appstore-status-error", isError);
  }

  function setCardError(card, message) {
    const error = card.querySelector("[data-card-error]");
    if (error) error.textContent = message || "";
  }

  function createTextElement(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text != null) element.textContent = String(text);
    return element;
  }

  function createAppstoreCard(app) {
    const appId = appIdOf(app);
    const card = document.createElement("article");
    card.className = "appstore-card";
    card.dataset.appId = appId;

    const head = createTextElement("div", "appstore-card-head");
    const icon = document.createElement("img");
    icon.className = "appstore-icon";
    icon.alt = "";
    icon.loading = "lazy";
    icon.referrerPolicy = "no-referrer";
    icon.addEventListener("error", () => icon.removeAttribute("src"));

    const copy = createTextElement("div", "appstore-card-copy");
    const name = createTextElement("b", "appstore-card-name");
    name.dataset.cardName = "";
    const subtitle = createTextElement("div", "muted appstore-card-subtitle");
    subtitle.dataset.cardSubtitle = "";
    copy.append(name, subtitle);

    const status = createTextElement("span", "badge info");
    status.dataset.status = "";
    head.append(icon, copy, status);

    const score = createTextElement("div", "appstore-score");
    const rating = createTextElement("b", "appstore-score-value");
    rating.dataset.rating = "";
    const change = createTextElement("span", "muted");
    change.dataset.change = "";
    score.append(rating, change);

    const meta = createTextElement("div", "muted");
    meta.dataset.meta = "";

    const chart = createTextElement("div", "appstore-chart");
    chart.dataset.chart = "";
    const chartEmpty = createTextElement(
      "div",
      "appstore-chart-empty",
      "等待更多数据"
    );
    chartEmpty.dataset.chartEmpty = "";
    chartEmpty.hidden = true;

    const error = createTextElement("div", "appstore-card-error");
    error.dataset.cardError = "";

    const actions = createTextElement("div", "appstore-actions");
    const register = createTextElement("button", "btn", "加入注册表");
    register.type = "button";
    register.dataset.register = "";
    const remove = createTextElement("button", "btn danger", "移除");
    remove.type = "button";
    remove.dataset.remove = "";
    actions.append(register, remove);
    register.addEventListener("click", () => {
      handleAppstoreAction(card, register, "register");
    });
    remove.addEventListener("click", () => {
      handleAppstoreAction(card, remove, "remove");
    });

    card.append(head, score, meta, chart, chartEmpty, error, actions);
    return card;
  }

  function updateActionState(card, app) {
    const register = card.querySelector("[data-register]");
    const remove = card.querySelector("[data-remove]");
    const busy = card.dataset.busy === "1";
    const registered = app.registered === true;
    register.disabled = busy || registered;
    register.textContent = registered ? "已加入注册表" : "加入注册表";
    remove.disabled = busy;
  }

  function updateAppstoreCard(card, app) {
    const appId = appIdOf(app);
    const icon = card.querySelector(".appstore-icon");
    const iconUrl = safeImageUrl(app.icon_url);
    if (iconUrl) icon.src = iconUrl;
    else icon.removeAttribute("src");

    card.querySelector("[data-card-name]").textContent =
      String(app.name || "App " + appId);
    card.querySelector("[data-card-subtitle]").textContent =
      String(app.country || "-") + " · app " + appId;

    const rating = finiteNumber(app.rating);
    card.querySelector("[data-rating]").textContent =
      rating == null ? "-" : rating.toFixed(2);

    const change = finiteNumber(app.change);
    card.querySelector("[data-change]").textContent =
      change == null
        ? "等待更多数据"
        : (change > 0 ? "+" : "") + change.toFixed(2);

    const ratingCount = finiteNumber(app.rating_count);
    const lastCollectedAt = formatTimestamp(app.last_collected_at, true);
    card.querySelector("[data-meta]").textContent =
      (ratingCount == null ? "0" : Math.trunc(ratingCount).toLocaleString())
      + " 评分 · "
      + (lastCollectedAt ? "采集于 " + lastCollectedAt : "尚未成功采集");

    const backendError = String(app.last_error || "").trim();
    const status = card.querySelector("[data-status]");
    status.textContent = backendError ? "异常" : app.stale ? "延迟" : "最新";
    status.className =
      "badge " + (backendError ? "err" : app.stale ? "warning" : "ok");
    status.title = backendError;
    setCardError(card, backendError || card.dataset.actionError || "");

    card.dataset.registered = app.registered === true ? "1" : "0";
    updateActionState(card, app);

    const chartElement = card.querySelector("[data-chart]");
    const chartEmpty = card.querySelector("[data-chart-empty]");
    const points = validPoints(app);
    const pendingApp = { ...app, points: points };
    appstorePending.set(appId, pendingApp);

    const chart = appstoreCharts.get(appId);
    if (points.length < 2) {
      chartElement.hidden = true;
      chartEmpty.hidden = false;
      if (chart) chart.clear();
      stopObservingCard(card);
      return;
    }

    chartElement.hidden = false;
    chartEmpty.hidden = true;
    if (chart) {
      updateAppstoreChart(chart, pendingApp, points);
    } else {
      observeAppstoreCard(card);
    }
  }

  function buildAppstoreChartOption(app, points) {
    const includeDate = appstoreWindow === "24h" || appstoreWindow === "7d";
    const theme = chartTheme();
    return {
      animationDuration: 250,
      ...theme,
      tooltip: {
        ...theme.tooltip,
        trigger: "axis",
        valueFormatter: value => Number(value).toFixed(2),
      },
      grid: { left: 4, right: 18, top: 14, bottom: 4, containLabel: true },
      xAxis: chartAxis({
        type: "category",
        boundaryGap: false,
        data: points.map(point => formatTimestamp(point.t, includeDate, includeDate)),
        axisLabel: { color: "#6b7789", fontSize: 10, hideOverlap: true, lineHeight: 13, margin: 10, fontFamily: CHART_FONT },
      }),
      yAxis: chartValueAxis({
        type: "value",
        min: 0,
        max: 5,
        splitNumber: 5,
        axisLabel: { color: "#6b7789", fontSize: 10, fontFamily: CHART_FONT },
      }),
      series: [{
        name: "评分",
        type: "line",
        showSymbol: false,
        smooth: false,
        data: points.map(point => point.rating),
        lineStyle: { width: 2 },
        areaStyle: chartArea("#2f5cf6", .16),
      }],
    };
  }

  function updateAppstoreChart(chart, app, points) {
    chart.setOption(buildAppstoreChartOption(app, points), true);
    chart.resize();
  }

  function ensureAppstoreChart(app) {
    const appId = appIdOf(app);
    const card = appstoreCards.get(appId);
    const points = validPoints(app);
    if (!card || points.length < 2) return;

    const chartElement = card.querySelector("[data-chart]");
    let chart = appstoreCharts.get(appId);
    if (!chart) {
      chart = echarts.init(chartElement);
      appstoreCharts.set(appId, chart);
    }
    updateAppstoreChart(chart, app, points);
  }

  function ensureAppstoreObserver() {
    if (appstoreObserver) return appstoreObserver;
    if (!("IntersectionObserver" in window)) return null;
    appstoreObserver = new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        const card = entry.target;
        const app = appstorePending.get(card.dataset.appId);
        appstoreObserver.unobserve(card);
        appstoreObservedCards.delete(card);
        if (app && validPoints(app).length >= 2) {
          ensureAppstoreChart(app);
        }
      }
    }, { rootMargin: "120px" });
    return appstoreObserver;
  }

  function observeAppstoreCard(card) {
    const observer = ensureAppstoreObserver();
    if (!observer) {
      const app = appstorePending.get(card.dataset.appId);
      if (app) ensureAppstoreChart(app);
      return;
    }
    if (appstoreObservedCards.has(card)) return;
    appstoreObservedCards.add(card);
    observer.observe(card);
  }

  function stopObservingCard(card) {
    if (appstoreObserver) appstoreObserver.unobserve(card);
    appstoreObservedCards.delete(card);
  }

  function removeAppstoreCard(appId) {
    const card = appstoreCards.get(appId);
    if (!card) return;
    stopObservingCard(card);
    appstorePending.delete(appId);
    const chart = appstoreCharts.get(appId);
    if (chart) chart.dispose();
    appstoreCharts.delete(appId);
    appstoreCards.delete(appId);
    card.remove();
  }

  function renderAppstoreCards(apps) {
    const grid = document.getElementById("appstore-grid");
    const safeApps = Array.isArray(apps) ? apps.filter(app => appIdOf(app)) : [];
    const existing = new Set(safeApps.map(appIdOf));

    for (const appId of [...appstoreCards.keys()]) {
      if (!existing.has(appId)) removeAppstoreCard(appId);
    }

    const empty = grid.querySelector(".appstore-empty");
    if (!safeApps.length) {
      if (!empty) {
        grid.append(createTextElement(
          "div",
          "panel muted appstore-empty",
          "还没有应用，点击右上角添加。"
        ));
      }
      return;
    }
    if (empty) empty.remove();

    for (const app of safeApps) {
      const appId = appIdOf(app);
      let card = appstoreCards.get(appId);
      if (!card) {
        card = createAppstoreCard(app);
        appstoreCards.set(appId, card);
        grid.append(card);
      }
      updateAppstoreCard(card, app);
    }
  }

  async function loadAppstore() {
    const requestId = ++appstoreRequestId;
    const requestedWindow = appstoreWindow;
    const [overview, appsResponse] = await Promise.all([
      api("/api/appstore/overview?window=" + encodeURIComponent(requestedWindow)),
      api("/api/appstore/apps"),
    ]);
    if (requestId !== appstoreRequestId) return;

    const metadata = new Map(
      (Array.isArray(appsResponse.apps) ? appsResponse.apps : [])
        .map(app => [appIdOf(app), app])
    );
    const apps = (Array.isArray(overview.apps) ? overview.apps : []).map(app => {
      const appId = appIdOf(app);
      const extra = metadata.get(appId) || {};
      return {
        ...app,
        registered: extra.registered === true,
        scheduler_running: extra.scheduler_running === true,
      };
    });

    renderAppstoreCards(apps);
    const collectionSeconds = finiteNumber(overview.collection_seconds) || 30;
    const refreshSeconds = finiteNumber(overview.refresh_seconds) || 10;
    setAppstoreStatus(
      collectionSeconds + " 秒采集 · "
      + refreshSeconds + " 秒刷新 · "
      + apps.length + " 个应用"
    );
  }

  async function safeLoadAppstore() {
    if (appstorePolling) return;
    appstorePolling = true;
    try {
      await loadAppstore();
    } catch (error) {
      setAppstoreStatus("连接失败，保留上次数据：" + error.message, true);
    } finally {
      appstorePolling = false;
    }
  }

  async function handleAppstoreAction(card, button, action) {
    const appId = card.dataset.appId;
    if (!appId || card.dataset.busy === "1") return;
    card.dataset.busy = "1";
    card.dataset.actionError = "";
    setCardError(card, "");
    updateActionState(card, appstorePending.get(appId) || {});
    button.disabled = true;

    const path = action === "register"
      ? "/api/appstore/apps/register?app_id=" + encodeURIComponent(appId)
      : "/api/appstore/apps/remove?app_id=" + encodeURIComponent(appId);
    try {
      await api(path, { method: "POST" });
      await loadAppstore();
    } catch (error) {
      card.dataset.actionError = error.message;
      setCardError(card, error.message);
    } finally {
      card.dataset.busy = "0";
      if (appstoreCards.has(appId)) {
        updateActionState(card, appstorePending.get(appId) || {});
      }
    }
  }

  function setFormError(message) {
    document.getElementById("appstore-error").textContent = message || "";
  }

  document.addEventListener("DOMContentLoaded", () => {
    safeLoadAppstore();
    setInterval(safeLoadAppstore, 10000);

    const form = document.getElementById("appstore-add-form");
    const input = document.getElementById("appstore-input");
    const country = document.getElementById("appstore-country");
    const save = document.getElementById("btn-save-appstore");

    document.getElementById("btn-add-appstore").addEventListener("click", () => {
      form.hidden = !form.hidden;
      if (!form.hidden) input.focus();
    });

    form.addEventListener("submit", async event => {
      event.preventDefault();
      setFormError("");
      save.disabled = true;
      try {
        await api("/api/appstore/apps", {
          method: "POST",
          body: JSON.stringify({
            input: input.value,
            country: country.value,
          }),
        });
        input.value = "";
        form.hidden = true;
        await loadAppstore();
      } catch (error) {
        setFormError(error.message);
      } finally {
        save.disabled = false;
      }
    });

    document.getElementById("appstore-window").addEventListener("click", event => {
      const button = event.target.closest("[data-window]");
      if (!button) return;
      appstoreWindow = button.dataset.window;
      for (const option of event.currentTarget.querySelectorAll("[data-window]")) {
        option.classList.toggle("active", option === button);
      }
      loadAppstore().catch(error => {
        setAppstoreStatus("连接失败，保留上次数据：" + error.message, true);
      });
    });

    window.addEventListener("resize", () => {
      for (const chart of appstoreCharts.values()) chart.resize();
    });
  });
})();
