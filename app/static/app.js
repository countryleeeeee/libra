"use strict";

const $ = (id) => document.getElementById(id);
let STATE = null;
let selectedDevice = null;
let seriesCache = [];
let pollGeneration = 0;
let seriesGeneration = 0;
let seriesDevice = null;
let demoBusy = false;
let previousEventsMarkup = null;
let connectionFailed = false;
let exportedThisSession = false;


const TYPE_LABEL = { tilt: "倾斜搬动", vibration: "快速振动", offline: "设备离线" };
const STATUS_LABEL = { pending: "待处理", acknowledged: "已确认", closed: "已关闭" };
const SEV_LABEL = { info: "提示", warning: "警告", critical: "严重" };

function fmtTime(ts) {
  if (ts == null) return "—";
  if (ts > 1e9) {
    const d = new Date(ts * 1000);
    const p = (n) => String(n).padStart(2, "0");
    return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  }
  return `T+${Number(ts).toFixed(1)}s`;
}

function relAgo(ts) {
  if (ts == null) return "—";
  if (ts > 1e9) {
    const dt = Math.max(0, Date.now() / 1000 - ts);
    if (dt < 60) return `${dt.toFixed(0)} 秒前`;
    if (dt < 3600) return `${(dt / 60).toFixed(1)} 分钟前`;
    return fmtTime(ts);
  }
  return fmtTime(ts);
}

async function api(url, opts) {
  const res = await fetch(url, opts);
  let data = null;
  try { data = await res.json(); } catch (e) { /* 非 json */ }
  if (!res.ok) throw new Error((data && data.error) || `HTTP ${res.status}`);
  return data;
}

// ---------------- 轮询 ----------------
async function fetchState() {
  const generation = ++pollGeneration;
  try {
    const snapshot = await api("/api/state");
    if (generation !== pollGeneration) return;
    STATE = snapshot;
    setConn(true);
    if (connectionFailed) setError(null);
    connectionFailed = false;
    render();
  } catch (e) {
    if (generation !== pollGeneration) return;
    connectionFailed = true;
    setConn(false);
    setError("无法连接后端：" + e.message + "（请确认服务已启动）");
  }
}

function setConn(ok) {
  const el = $("connTag");
  el.textContent = ok ? "● 已连接后端" : "● 连接断开";
  el.className = "env-tag " + (ok ? "ok" : "bad");
}

function setError(msg) {
  const bar = $("errorBar");
  if (msg) { bar.textContent = "⚠️ " + msg; bar.style.display = "block"; }
  else { bar.style.display = "none"; }
}

// ---------------- 渲染 ----------------
function render() {
  if (!STATE) return;
  renderInfo();
  renderReviewPath();
  renderOverview();
  renderDevices();
  syncChartDeviceSelect();
  renderEvents();
  renderDemo();
  loadSeries();
}

function renderInfo() {
  const info = STATE.info || {};
  $("verTag").textContent = "v" + (STATE.version || "0.2-RC");
  $("bindInfo").innerHTML = info.local_only
    ? "<b>当前为本机私有运行</b>（127.0.0.1，未公网部署）；真机/模拟数据相互隔离。"
    : "绑定地址：" + escapeHtml(info.bind_host || "") + "（自行评估网络暴露，本任务未公网部署）";
}

function renderReviewPath() {
  const hasDemo = STATE.devices.some((d) => d.source === "sim") || Boolean(STATE.demo?.running);
  const hasTrend = seriesCache.length > 0;
  const hasEvent = STATE.events.length > 0;
  const hasAck = STATE.events.some((e) => e.status === "acknowledged" || e.status === "closed");
  const hasClose = STATE.events.some((e) => e.status === "closed");
  const done = {
    demo: hasDemo, trend: hasTrend, detect: hasEvent,
    ack: hasAck, close: hasClose, export: exportedThisSession,
  };
  let firstPending = -1;
  document.querySelectorAll("#reviewSteps li").forEach((li, i) => {
    const k = li.getAttribute("data-step");
    li.classList.remove("done", "active");
    if (done[k]) li.classList.add("done");
    else if (firstPending < 0) { firstPending = i; li.classList.add("active"); }
  });
}

function renderOverview() {
  const devs = STATE.devices;
  const online = devs.filter((d) => d.online).length;
  const offline = devs.length - online;
  const pending = STATE.events.filter((e) => e.status === "pending").length;
  const reals = devs.filter((d) => d.source === "real").length;
  const sims = devs.filter((d) => d.source === "sim").length;
  $("overview").innerHTML = `
    <div class="card accent"><div class="num">${devs.length}</div><div class="lbl">接入设备（真机 ${reals} / 模拟 ${sims}）</div></div>
    <div class="card ok"><div class="num">${online}</div><div class="lbl">在线</div></div>
    <div class="card danger"><div class="num">${offline}</div><div class="lbl">离线</div></div>
    <div class="card warn"><div class="num">${pending}</div><div class="lbl">待处理事件</div></div>`;
}

function renderDevices() {
  if (!STATE) return;
  const box = $("devices");
  const fs = $("filterSource").value;
  let devs = STATE.devices;
  if (fs) devs = devs.filter((d) => d.source === fs);
  if (!devs.length) {
    box.innerHTML = `<div class="empty" style="position:static;padding:20px">${STATE.devices.length ? "当前筛选下无设备" : "暂无设备。点击上方「开始模拟演示」生成模拟数据，或接入真机上报。"}</div>`;
    return;
  }
  box.innerHTML = devs.map((d) => {
    const ls = d.last_sample || {};
    const meta = d.meta || {};
    const hasPending = STATE.events.some((e) => e.device_id === d.device_id && e.status === "pending");
    const cls = !d.online ? "offline" : hasPending ? "pending" : "";
    const srcTag = d.source === "sim"
      ? `<span class="tag sim">模拟演示</span>`
      : `<span class="tag real">真机</span>`;
    const clockBadge = meta.clock_anomaly ? `<span class="badge clockbadge" title="检测到设备时间戳倒退">时钟异常</span>` : "";
    const fw = meta.firmware_version ? ` · 固件 ${escapeHtml(String(meta.firmware_version))}` : "";
    return `<div class="device ${cls} src-${d.source}">
      <div class="dhead">
        <span class="did">${escapeHtml(d.device_id)} ${srcTag}</span>
        <span class="dhead-right"><span class="badge ${d.online ? "online" : "offline"}">${d.online ? "在线" : "离线"}</span>${clockBadge}</span>
      </div>
      <div class="meta">最后上报：${relAgo(d.last_report_at)} · 来源：${d.source}${fw}</div>
      <div class="metrics">
        <div class="metric">倾角<b>${ls.tilt != null ? ls.tilt.toFixed(1) + "°" : "—"}</b></div>
        <div class="metric">振动<b>${ls.vibration != null ? ls.vibration.toFixed(2) + "g" : "—"}</b></div>
        <div class="metric">aX<b>${ls.ax != null ? ls.ax.toFixed(2) : "—"}</b></div>
        <div class="metric">aY<b>${ls.ay != null ? ls.ay.toFixed(2) : "—"}</b></div>
        <div class="metric">aZ<b>${ls.az != null ? ls.az.toFixed(2) : "—"}</b></div>
      </div>
    </div>`;
  }).join("");
}

function syncChartDeviceSelect() {
  const sel = $("chartDevice");
  const ids = STATE.devices.map((d) => d.device_id);
  const cur = sel.value;
  if (Array.from(sel.options, (option) => option.value).join("\n") !== ids.join("\n")) {
    sel.replaceChildren(...ids.map((id) => new Option(id, id)));
  }
  if (ids.includes(cur)) sel.value = cur;
  else if (ids.length) sel.value = ids[0];
  selectedDevice = sel.value || null;
}

// ---------------- 事件 ----------------
function renderEvents() {
  if (!STATE) return;
  const fs = $("filterStatus").value;
  const ft = $("filterType").value;
  let evs = STATE.events;
  if (fs) evs = evs.filter((e) => e.status === fs);
  if (ft) evs = evs.filter((e) => e.type === ft);
  const box = $("events");
  if (!evs.length) {
    updateEventsMarkup(box, `<div class="empty" style="position:static;padding:18px">${STATE.events.length ? "当前筛选下无事件" : "暂无事件。启动演示后将自动产生倾斜/振动/离线事件。"}</div>`);
    return;
  }
  const statusOrder = { pending: 0, acknowledged: 1, closed: 2 };
  const ordered = [...evs].sort((a, b) => statusOrder[a.status] - statusOrder[b.status]);
  const devices = new Map(STATE.devices.map((device) => [device.device_id, device.source]));
  updateEventsMarkup(box, ordered.map((e) => {
    const source = devices.get(e.device_id);
    const sourceTag = source === "sim" ? '<span class="tag sim">模拟演示</span>'
      : source === "real" ? '<span class="tag real">真机</span>' : "";
    const disp = (e.dispositions || []).map((d) =>
      `<div>· ${d.action === "note" ? "备注" : d.action === "acknowledge" ? "确认" : "关闭"} ${escapeHtml(d.operator || "")} @ ${fmtTime(d.created_at)}${d.note ? "：" + escapeHtml(d.note) : ""}</div>`
    ).join("") || `<div>· 暂无处置记录</div>`;
    const actions = [];
    if (e.status === "pending") actions.push(`<button class="btn small" onclick="ackEvent(${e.id})">确认</button>`);
    if (e.status !== "closed") actions.push(`<button class="btn small" onclick="closeEvent(${e.id})">关闭</button>`);
    actions.push(`<button class="btn small ghost" onclick="noteEvent(${e.id})">添加备注</button>`);
    return `<div class="event ${e.status}">
      <div class="ehead">
        <span class="etype">${TYPE_LABEL[e.type] || e.type} <span style="font-size:12px;color:var(--muted)">${SEV_LABEL[e.severity] || e.severity} · ${escapeHtml(e.device_id)}</span> ${sourceTag}</span>
        <span class="estatus ${e.status}">${STATUS_LABEL[e.status] || e.status}</span>
      </div>
      <div class="etime">开始 ${fmtTime(e.started_at)} · 检测 ${fmtTime(e.detected_at)}${e.acknowledged_at ? " · 确认 " + fmtTime(e.acknowledged_at) : ""}${e.closed_at ? " · 关闭 " + fmtTime(e.closed_at) : ""}</div>
      <div class="disp">${disp}</div>
      <div class="eactions">${actions.join("")}</div>
    </div>`;
  }).join(""));
}

function updateEventsMarkup(box, markup) {
  if (previousEventsMarkup === markup) return;
  previousEventsMarkup = markup;
  box.innerHTML = markup;
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

async function ackEvent(id) {
  try { await api(`/api/events/${id}/ack`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ operator: "值班员" }) }); await fetchState(); }
  catch (e) { setError("确认失败：" + e.message); }
}
async function closeEvent(id) {
  const note = prompt("关闭事件备注（可留空）：", "现场已核实");
  if (note === null) return;
  try { await api(`/api/events/${id}/close`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ operator: "值班员", note }) }); await fetchState(); }
  catch (e) { setError("关闭失败：" + e.message); }
}
async function noteEvent(id) {
  const note = prompt("添加处置备注：", "");
  if (!note) return;
  try { await api(`/api/events/${id}/note`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ operator: "值班员", note }) }); await fetchState(); }
  catch (e) { setError("备注失败：" + e.message); }
}

// ---------------- 模拟演示 ----------------
function renderDemo() {
  const status = STATE?.demo || {};
  const d = status.running || STATE?.devices.some((device) => device.source === "sim") ? status : {};
  const fill = $("demoFill");
  fill.style.width = `${Math.round((d.progress || 0) * 100)}%`;
  const message = d.message || "空闲";
  if ($("demoStatus").textContent !== message) $("demoStatus").textContent = message;
  $("demoStart").disabled = demoBusy || !!d.running;
  $("reviewReset").disabled = demoBusy || !!d.running;
  const order = ["rest", "tilt", "vibration", "offline", "recover"];
  const idx = order.indexOf(d.phase);
  document.querySelectorAll("#demoSteps li").forEach((li, i) => {
    li.classList.remove("active", "done");
    if (idx >= 0 && i < idx) li.classList.add("done");
    if (idx >= 0 && i === idx) li.classList.add("active");
    if (d.phase === "done") li.classList.add("done");
  });
}

async function runDemoAction(action, failureMessage) {
  if (!STATE || demoBusy) return;
  demoBusy = true;
  renderDemo();
  setError(null);
  try {
    const result = await api(`/api/demo/${action}`, { method: "POST" });
    if (!result.ok) throw new Error(result.message || "服务未完成操作");
    if (action === "reset") {
      selectedDevice = null;
      seriesCache = [];
      exportedThisSession = false;
    }
    await fetchState();
  } catch (error) {
    setError(failureMessage + error.message);
  } finally {
    demoBusy = false;
    renderDemo();
  }
}

function startDemo() {
  return runDemoAction("start", "启动演示失败：");
}

function resetDemo() {
  if (!STATE || demoBusy || !confirm("确认清空模拟设备的数据与事件？真机数据不受影响。")) return;
  return runDemoAction("reset", "重置失败：");
}

// ---------------- 趋势图 ----------------
async function loadSeries() {
  const device = selectedDevice;
  const generation = ++seriesGeneration;
  if (seriesDevice !== device) {
    seriesCache = [];
    seriesDevice = device;
    drawChart();
  }
  if (!device) return;
  let series;
  try {
    const latest = STATE.devices.find((item) => item.device_id === device)?.last_sample?.ts;
    const query = new URLSearchParams({ limit: "4000" });
    if (Number.isFinite(latest)) query.set("from", String(latest - 3600));
    const response = await api(`/api/devices/${encodeURIComponent(device)}/series?${query}`);
    series = response.series || [];
  } catch {
    return;
  }
  if (generation !== seriesGeneration || selectedDevice !== device) return;
  seriesCache = series;
  drawChart();
  renderReviewPath();
}

const LINES = [
  { key: "tilt", label: "倾角(°)", color: "#fbbf24", group: "tilt", on: () => $("showTilt").checked },
  { key: "vibration", label: "振动(g)", color: "#f87171", group: "vib", on: () => $("showVib").checked },
  { key: "ax", label: "aX(g)", color: "#38bdf8", group: "acc", on: () => $("showAxes").checked },
  { key: "ay", label: "aY(g)", color: "#34d399", group: "acc", on: () => $("showAxes").checked },
  { key: "az", label: "aZ(g)", color: "#a78bfa", group: "acc", on: () => $("showAxes").checked },
];

function drawChart() {
  const canvas = $("trend");
  const wrap = canvas.parentElement;
  const emptyEl = $("chartEmpty");
  const data = seriesCache;
  const W = wrap.clientWidth;
  const H = W < 460 ? 240 : 300;
  const dpr = window.devicePixelRatio || 1;
  canvas.width = W * dpr;
  canvas.height = H * dpr;
  canvas.style.width = W + "px";
  canvas.style.height = H + "px";
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, W, H);
  if (!data.length) { emptyEl.style.display = "flex"; $("legend").innerHTML = ""; return; }
  emptyEl.style.display = "none";

  const rangeSel = $("chartRange").value;
  let rows = data;
  if (rangeSel !== "all") {
    const maxTs = data[data.length - 1].ts;
    const minTs = maxTs - Number(rangeSel);
    rows = data.filter((d) => d.ts >= minTs);
    if (!rows.length) rows = data.slice(-200);
  }

  const padL = 44, padR = 14, padT = 14, padB = 26;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const tsMin = rows[0].ts, tsMax = rows[rows.length - 1].ts;
  const xOf = (ts) => padL + (tsMax === tsMin ? 0 : ((ts - tsMin) / (tsMax - tsMin)) * plotW);

  const groups = {};
  const activeLines = LINES.filter((l) => l.on());
  activeLines.forEach((l) => {
    if (!groups[l.group]) groups[l.group] = { min: Infinity, max: -Infinity };
    rows.forEach((r) => {
      const v = r[l.key];
      if (v < groups[l.group].min) groups[l.group].min = v;
      if (v > groups[l.group].max) groups[l.group].max = v;
    });
  });
  Object.values(groups).forEach((g) => {
    if (g.max - g.min < 1e-6) { g.min -= 1; g.max += 1; }
    const pad = (g.max - g.min) * 0.1;
    g.min -= pad; g.max += pad;
  });
  const yOf = (v, group) => {
    const g = groups[group];
    return padT + plotH - ((v - g.min) / (g.max - g.min)) * plotH;
  };

  ctx.strokeStyle = "#233244"; ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const y = padT + (plotH / 4) * i;
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
  }
  ctx.fillStyle = "#8ba0b6"; ctx.font = "11px sans-serif"; ctx.textAlign = "center";
  const timeTicks = W < 460 ? 2 : 4;
  for (let i = 0; i <= timeTicks; i++) {
    const ts = tsMin + (tsMax - tsMin) * (i / timeTicks);
    const label = fmtTime(ts);
    ctx.fillText(ts > 1e9 && W < 460 ? label.slice(-8) : label, xOf(ts), H - 8);
    if (tsMin === tsMax) break;
  }

  // 采样窗约为 1 秒，超过 3 秒的缺测不做连线插值。
  const maxGap = 3;

  activeLines.forEach((l) => {
    ctx.strokeStyle = l.color;
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    rows.forEach((r, i) => {
      const x = xOf(r.ts), y = yOf(r[l.key], l.group);
      if (i === 0 || r.ts - rows[i - 1].ts > maxGap) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();
  });

  $("legend").innerHTML = activeLines.map((l) => {
    const g = groups[l.group];
    return `<span><i style="background:${l.color}"></i>${l.label} <span style="color:#5f7488">[${g.min.toFixed(1)}~${g.max.toFixed(1)}]</span></span>`;
  }).join("") + `<span style="color:#5f7488">同单位指标共用量程 · 断线处为缺测</span>`;
}

// ---------------- 导出 ----------------
async function exportCsv() {
  if (!STATE) return;
  const button = $("exportBtn");
  button.disabled = true;
  setError(null);
  const params = new URLSearchParams();
  const status = $("filterStatus").value;
  if (status) params.set("status", status);
  try {
    const response = await fetch("/api/export/events.csv?" + params);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = "events.csv";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    exportedThisSession = true;
    renderReviewPath();
  } catch (error) {
    setError("导出失败：" + error.message);
  } finally {
    button.disabled = false;
  }
}

// ---------------- 事件绑定 ----------------
function bind() {
  $("chartDevice").addEventListener("change", () => { selectedDevice = $("chartDevice").value; loadSeries(); });
  ["showTilt", "showVib", "showAxes", "chartRange"].forEach((id) =>
    $(id).addEventListener("change", drawChart));
  $("filterStatus").addEventListener("change", renderEvents);
  $("filterType").addEventListener("change", renderEvents);
  $("filterSource").addEventListener("change", renderDevices);
  $("exportBtn").addEventListener("click", exportCsv);
  $("demoStart").addEventListener("click", startDemo);
  $("reviewReset").addEventListener("click", resetDemo);
  window.addEventListener("resize", () => drawChart());
}

bind();
fetchState();
setInterval(fetchState, 1200);
