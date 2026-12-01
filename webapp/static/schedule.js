// 概览页：定时巡检设置读取与保存

function scheduleModeButtons() {
  return Array.from(document.querySelectorAll("#schedule-mode button"));
}

function activeScheduleMode() {
  return document.querySelector("#schedule-mode button.active").dataset.mode;
}

function applyScheduleMode(mode) {
  scheduleModeButtons().forEach(b => b.classList.toggle("active", b.dataset.mode === mode));
  const daily = mode === "daily";
  document.getElementById("schedule-interval-field").hidden = daily;
  document.getElementById("schedule-start-now-field").hidden = daily;
  const startNow = !daily && document.getElementById("schedule-start-now").checked;
  document.getElementById("schedule-time-field").hidden = startNow;
  document.getElementById("schedule-time-label").textContent = daily ? "每日时间" : "固定时间";
}

function syncScheduleForm(d) {
  const daily = d.interval_minutes === 0;
  const startNow = !daily && !!d.start_now;
  document.getElementById("schedule-start-now").checked = startNow;
  document.getElementById("schedule-time").value = (d.start_at || "09:00").slice(0, 5);
  document.getElementById("schedule-interval-minutes").value = daily ? 10 : (d.interval_minutes || 10);
  applyScheduleMode(daily ? "daily" : "interval");
  document.getElementById("schedule-summary").textContent = d.description || "";
}

async function loadScheduleSettings() {
  const d = await api("/api/schedule");
  syncScheduleForm(d);
}

function scheduleError(msg) {
  const el = document.getElementById("schedule-status");
  el.textContent = msg;
  el.classList.add("is-error");
}

async function saveScheduleSettings() {
  const mode = activeScheduleMode();
  const intervalRaw = document.getElementById("schedule-interval-minutes").value;
  const timeValue = document.getElementById("schedule-time").value;
  const startNow = document.getElementById("schedule-start-now").checked;
  const body = { start_now: false, start_at: timeValue || "09:00" };

  if (mode === "interval") {
    const interval = Number(intervalRaw);
    if (!Number.isInteger(interval) || interval < 1) {
      scheduleError("间隔必须是大于 0 的整数分钟");
      return;
    }
    body.interval_minutes = interval;
    body.start_now = startNow;
    body.start_at = startNow ? null : (timeValue || "09:00");
  } else {
    body.interval_minutes = 0;
    body.start_now = false;
  }

  const statusEl = document.getElementById("schedule-status");
  statusEl.classList.remove("is-error");
  statusEl.textContent = "保存中…";
  try {
    const d = await api("/api/schedule", {
      method: "POST",
      body: JSON.stringify(body),
    });
    syncScheduleForm(d);
    statusEl.textContent = d.scheduler_active
      ? "已保存并立即生效：" + d.description
      : "已保存（当前未运行 Web 调度器）";
  } catch (e) {
    scheduleError(e.message);
  }
}

document.addEventListener("DOMContentLoaded", () => {
  loadScheduleSettings().catch(e => scheduleError(e.message));
  scheduleModeButtons().forEach(b => {
    b.addEventListener("click", () => applyScheduleMode(b.dataset.mode));
  });
  document.getElementById("schedule-start-now").addEventListener("change", () => {
    applyScheduleMode("interval");
  });
  document.getElementById("btn-save-schedule").addEventListener("click", saveScheduleSettings);
});
