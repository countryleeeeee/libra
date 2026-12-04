"use strict";

const $ = (id) => document.getElementById(id);
let STATE = null;
let selectedDevice = null;
let seriesCache = [];
let demoPollTimer = null;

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
  try {
    STATE = await api("/api/state");
    setConn(true);
    render();
  } catch (e) {
    setConn(false);
  }
}

function setConn(ok) {
  const el = $("connTag");
  el.textContent = ok ? "● 已连接后端" : "● 连接断开";
  el.className = "env-tag " + (ok ? "ok" : "bad");
}

// ---------------- 渲染 ----------------
function render() {
  if (!STATE) return;
  renderOverview();
  renderDevices();
  syncChartDeviceSelect();
  renderEvents();
  renderDemo();
  loadSeries();
}

function renderOverview() {
  const devs = STATE.devices;
  const online = devs.filter((d) => d.online).length;
  const offline = devs.length - online;
  const pending = STATE.events.filter((e) => e.status === "pending").length;
  $("overview").innerHTML = `
    <div class="card accent"><div class="num">${devs.length}</div><div class="lbl">接入设备</div></div>
    <div class="card ok"><div class="num">${online}</div><div class="lbl">在线</div></div>
    <div class="card danger"><div class="num">${offline}</div><div class="lbl">离线</div></div>
    <div class="card warn"><div class="num">${pending}</div><div class="lbl">待处理事件</div></div>`;
}

function renderDevices() {
  const box = $("devices");
  if (!STATE.devices.length) {
    box.innerHTML = `<div class="empty" style="position:static;padding:20px">暂无设备。点击下方「模拟演示」开始。</div>`;
    return;
  }
  box.innerHTML = STATE.devices.map((d) => {
    const ls = d.last_sample || {};
    const hasPending = STATE.events.some((e) => e.device_id === d.device_id && e.status === "pending");
    const cls = !d.online ? "offline" : hasPending ? "pending" : "";
    const srcTag = d.source === "sim" ? `<span class="tag sim">模拟演示</span>` : `<span class="tag real" style="background:#113026;color:#34d399">真机</span>`;
    return `<div class="device ${cls}">
      <div class="dhead">
        <span class="did">${d.device_id} ${srcTag}</span>
        <span class="badge ${d.online ? "online" : "offline"}">${d.online ? "在线" : "离线"}</span>
      </div>
      <div class="meta">最后上报：${relAgo(d.last_report_at)} · 来源：${d.source}</div>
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
  sel.innerHTML = ids.map((id) => `<option value="${id}">${id}</option>`).join("");
  if (ids.includes(cur)) sel.value = cur;
  else if (ids.length) sel.value = ids[0];
  selectedDevice = sel.value || null;
}

// ---------------- 事件 ----------------
function renderEvents() {
  const fs = $("filterStatus").value;
  const ft = $("filterType").value;
  let evs = STATE.events;
  if (fs) evs = evs.filter((e) => e.status === fs);
  if (ft) evs = evs.filter((e) => e.type === ft);
  const box = $("events");
  if (!evs.length) {
    box.innerHTML = `<div class="empty" style="position:static;padding:18px">暂无事件</div>`;
    return;
  }
  box.innerHTML = evs.map((e) => {
    const disp = (e.dispositions || []).map((d) =>
      `<div>· ${d.action === "note" ? "备注" : d.action === "acknowledge" ? "确认" : "关闭"} ${d.operator || ""} @ ${fmtTime(d.created_at)}${d.note ? "：" + escapeHtml(d.note) : ""}</div>`
    ).join("") || `<div>· 暂无处置记录</div>`;
    const actions = [];
    if (e.status === "pending") actions.push(`<button class="btn small" onclick="ackEvent(${e.id})">确认</button>`);
    if (e.status !== "closed") actions.push(`<button class="btn small" onclick="closeEvent(${e.id})">关闭</button>`);
    actions.push(`<button class="btn small ghost" onclick="noteEvent(${e.id})">添加备注</button>`);
    return `<div class="event ${e.status}">
      <div class="ehead">
        <span class="etype">${TYPE_LABEL[e.type] || e.type} <span style="font-size:12px;color:var(--muted)">${SEV_LABEL[e.severity] || e.severity} · ${e.device_id}</span></span>
        <span class="estatus ${e.status}">${STATUS_LABEL[e.status] || e.status}</span>
      </div>
      <div class="etime">开始 ${fmtTime(e.started_at)} · 检测 ${fmtTime(e.detected_at)}${e.acknowledged_at ? " · 确认 " + fmtTime(e.acknowledged_at) : ""}${e.closed_at ? " · 关闭 " + fmtTime(e.closed_at) : ""}</div>
      <div class="disp">${disp}</div>
      <div class="eactions">${actions.join("")}</div>
    </div>`;
  }).join("");
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

async function ackEvent(id) {
  try { await api(`/api/events/${id}/ack`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ operator: "值班员" }) }); await fetchState(); }
  catch (e) { alert("确认失败：" + e.message); }
}
async function closeEvent(id) {
  const note = prompt("关闭事件备注（可留空）：", "现场已核实");
  if (note === null) return;
  try { await api(`/api/events/${id}/close`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ operator: "值班员", note }) }); await fetchState(); }
  catch (e) { alert("关闭失败：" + e.message); }
}
async function noteEvent(id) {
  const note = prompt("添加处置备注：", "");
  if (!note) return;
  try { await api(`/api/events/${id}/note`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ operator: "值班员", note }) }); await fetchState(); }
  catch (e) { alert("备注失败：" + e.message); }
}

// ---------------- 模拟演示 ----------------
function renderDemo() {
  const d = (STATE && STATE.demo) || {};
  const fill = $("demoFill");
  fill.style.width = `${Math.round((d.progress || 0) * 100)}%`;
  $("demoStatus").textContent = d.message || "空闲";
  $("demoStart").disabled = !!d.running;
  document.querySelectorAll("#demoSteps li").forEach((li) => {
    li.classList.remove("active", "done");
  });
  const order = ["rest", "tilt", "vibration", "offline", "recover"];
  const idx = order.indexOf(d.phase);
  document.querySelectorAll("#demoSteps li").forEach((li, i) => {
    if (idx >= 0 && i < idx) li.classList.add("done");
    if (idx >= 0 && i === idx) li.classList.add("active");
    if (d.phase === "done") li.classList.add("done");
  });
  if (d.running && !demoPollTimer) {
    demoPollTimer = setInterval(fetchState, 800);
  } else if (!d.running && demoPollTimer) {
    clearInterval(demoPollTimer);
    demoPollTimer = null;
  }
}

async function startDemo() {
  try {
    $("demoStart").disabled = true;
    const res = await api("/api/demo/start", { method: "POST" });
    if (!res.ok) alert(res.message || "启动失败");
    await fetchState();
  } catch (e) { alert("启动演示失败：" + e.message); $("demoStart").disabled = false; }
}

async function resetDemo() {
  if (!confirm("确认清空模拟设备的数据与事件？真机数据不受影响。")) return;
  try { await api("/api/demo/reset", { method: "POST" }); selectedDevice = null; await fetchState(); }
  catch (e) { alert("重置失败：" + e.message); }
}

// ---------------- 趋势图 ----------------
async function loadSeries() {
  if (!selectedDevice) { seriesCache = []; drawChart(); return; }
  try {
    const res = await api(`/api/devices/${encodeURIComponent(selectedDevice)}/series?limit=4000`);
    seriesCache = res.series || [];
  } catch (e) { seriesCache = []; }
  drawChart();
}

function downsample(arr, max) {
  if (arr.length <= max) return arr;
  const step = Math.ceil(arr.length / max);
  const out = [];
  for (let i = 0; i < arr.length; i += step) out.push(arr[i]);
  return out;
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
  const data = downsample(seriesCache, 700);
  const W = wrap.clientWidth;
  const H = 300;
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

  // 分组归一化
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

  // 网格
  ctx.strokeStyle = "#233244"; ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const y = padT + (plotH / 4) * i;
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
  }
  // 时间轴标签
  ctx.fillStyle = "#8ba0b6"; ctx.font = "11px sans-serif"; ctx.textAlign = "center";
  for (let i = 0; i <= 4; i++) {
    const ts = tsMin + (tsMax - tsMin) * (i / 4);
    const x = xOf(ts);
    ctx.fillText(fmtTime(ts).replace("T+", "").replace("s", "s"), x, H - 8);
  }

  // 线
  activeLines.forEach((l) => {
    ctx.strokeStyle = l.color;
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    rows.forEach((r, i) => {
      const x = xOf(r.ts), y = yOf(r[l.key], l.group);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();
  });

  // 图例 + 量程
  $("legend").innerHTML = activeLines.map((l) => {
    const g = groups[l.group];
    return `<span><i style="background:${l.color}"></i>${l.label} <span style="color:#5f7488">[${g.min.toFixed(1)}~${g.max.toFixed(1)}]</span></span>`;
  }).join("") + `<span style="color:#5f7488">各指标按自身量程缩放</span>`;
}

// ---------------- 导出 ----------------
function exportCsv() {
  const params = new URLSearchParams();
  const fs = $("filterStatus").value;
  if (fs) params.set("status", fs);
  window.location = "/api/export/events.csv?" + params.toString();
}

// ---------------- 事件绑定 ----------------
function bind() {
  $("chartDevice").addEventListener("change", () => { selectedDevice = $("chartDevice").value; loadSeries(); });
  ["showTilt", "showVib", "showAxes", "chartRange"].forEach((id) =>
    $(id).addEventListener("change", drawChart));
  $("filterStatus").addEventListener("change", renderEvents);
  $("filterType").addEventListener("change", renderEvents);
  $("exportBtn").addEventListener("click", exportCsv);
  $("demoStart").addEventListener("click", startDemo);
  $("demoReset").addEventListener("click", resetDemo);
  window.addEventListener("resize", () => drawChart());
}

bind();
fetchState();
setInterval(fetchState, 1600);
