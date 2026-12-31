const samples = [];
const maxSamples = 1800;
let previousDraft = null;
let paused = false;
let timer = null;
let latest = null;
let logLines = [];
let logModified;
let clearMarker = null;
let clearModified = null;
let experimentSignature = null;

const $ = id => document.getElementById(id);
const finite = value => typeof value === "number" && Number.isFinite(value);
const number = (value, digits = 1) => finite(value) ? value.toFixed(digits) : "--";
const integer = value => finite(value) ? Math.round(value).toLocaleString("zh-CN") : "--";
const compact = value => finite(value) ? new Intl.NumberFormat("zh-CN", { notation: "compact", maximumFractionDigits: 1 }).format(value) : "--";

function text(id, value) {
  $(id).textContent = value;
}

function duration(seconds) {
  if (!finite(seconds)) return "--";
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor(seconds % 86400 / 3600);
  const minutes = Math.floor(seconds % 3600 / 60);
  return days ? `${days}天 ${hours}时 ${minutes}分` : hours ? `${hours}时 ${minutes}分` : `${minutes}分 ${Math.floor(seconds % 60)}秒`;
}

function modelName(path) {
  if (!path) return "llama-server 未连接";
  const parts = path.split(/[\\/]/);
  if (parts.includes("UD-IQ4_XS")) return "Qwen4-35B-A3B · UD-IQ4_XS";
  return parts[parts.length - 1] || "Qwen4";
}

function configRows(id, rows) {
  const list = $(id);
  list.replaceChildren();
  rows.forEach(([label, value]) => {
    const term = document.createElement("dt");
    const detail = document.createElement("dd");
    term.textContent = label;
    detail.textContent = value ?? "--";
    detail.title = value ?? "";
    list.append(term, detail);
  });
}

function fillRow(body, values) {
  const row = body.insertRow();
  values.forEach(value => {
    const cell = row.insertCell();
    cell.textContent = value ?? "--";
  });
  return row;
}

function renderExperiment(data) {
  const config = data.config || {};
  const scenario = config.scenario || {};
  const summary = data.summary || {};
  const decision = data.decision || {};
  const state = data.state || {};
  $("experiment-panel").classList.remove("hidden");
  text("experiment-path", data.path || "e2e-iter 实验输出");
  text("experiment-id", config.experiment_id || summary.experiment_id || "--");
  text("experiment-type", config.comparison_type || summary.comparison_type || "--");
  text("experiment-context", `${integer(scenario.context_capacity)} / ${integer(scenario.prompt_tokens)} tokens`);
  text("experiment-quality", `${config.quality?.status || summary.quality?.status || "--"} · ${config.quality?.mode || summary.quality?.mode || "--"}`);
  text("experiment-screen", `${summary.stage || "未筛选"} · ${summary.noise || "未见 PAUSE"}`);
  text("experiment-progress", `${state.status || "--"} · ${integer(state.completed)} / ${integer(state.total)}`);
  const gate = decision.status ? `${decision.gate || "gate"}: ${decision.status}` : "未判定";
  text("experiment-gate", gate);
  $("experiment-gate").className = `gate-badge ${decision.status || "pending"}`;
  $("experiment-gate").title = (decision.reasons || []).join("\n");

  const comparisons = $("experiment-comparisons");
  comparisons.replaceChildren();
  const entries = Object.entries(summary.comparisons || {});
  if (!entries.length) fillRow(comparisons, ["暂无基线/候选对比", "--", "--", "--", "--", "--"]);
  entries.forEach(([name, item]) => {
    const verdict = fillRow(comparisons, [
      name,
      item.verdict,
      finite(item.improvement_pct) ? `${number(item.improvement_pct, 2)}%` : "--",
      `${integer(item.robust_wins)} / ${Object.keys(item.prompts || {}).length}`,
      finite(item.sign_fraction) ? `${number(item.sign_fraction * 100, 0)}%` : "--",
      item.quality_passed ? "通过" : "未通过",
    ]);
    verdict.cells[1].className = `verdict ${item.verdict || "suspect"}`;
  });

  const runs = $("experiment-runs");
  runs.replaceChildren();
  const recent = (data.runs || []).slice(-8).reverse();
  if (!recent.length) fillRow(runs, ["暂无请求", "--", "--", "--", "--", "--"]);
  recent.forEach(item => {
    fillRow(runs, [
      `${item.arm_id || "--"} / ${item.prompt_id || "--"}`,
      item.role || "--",
      finite(item.ttft_ms) ? `${number(item.ttft_ms, 0)} ms` : "--",
      finite(item.prefill_tps) ? `${number(item.prefill_tps)} tok/s` : "--",
      finite(item.decode_tps) ? `${number(item.decode_tps)} tok/s` : "--",
      item.quality_passed == null ? "--" : item.quality_passed ? "通过" : "失败",
    ]);
  });
}

async function updateExperiment() {
  try {
    const response = await fetch("/api/experiment", { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    if (!data.enabled) {
      $("experiment-panel").classList.add("hidden");
      experimentSignature = null;
      return;
    }
    const signature = JSON.stringify([data.state?.updated_at, data.summary?.generated_at, data.decision?.decided_at, data.runs?.length]);
    if (signature === experimentSignature) return;
    experimentSignature = signature;
    renderExperiment(data);
  } catch (error) {
    text("experiment-gate", `实验读取失败：${error.message}`);
  }
}

function setConnection(online, label) {
  $("connection").classList.toggle("offline", !online);
  text("connection-text", label);
}

function update(data) {
  latest = data;
  const engine = data.engine;
  const metrics = data.metrics;
  const hardware = data.hardware;
  const gpu = hardware.gpu;
  const online = engine.status === "online";
  setConnection(online, online ? "引擎在线" : "引擎离线");

  text("model-name", modelName(engine.model_path));
  text("model-meta", `${engine.model_ftype || "--"} · ${engine.spec_type || "DFlash2"} · KV ${engine.kv_k || "--"}/${engine.kv_v || "--"}`);
  text("build", engine.build || "--");
  text("process", engine.pid ? `PID ${engine.pid}` : "--");
  text("uptime", duration(engine.uptime_s));
  text("sample-time", new Date(data.timestamp * 1000).toLocaleTimeString("zh-CN", { hour12: false }));

  text("decode-tps", number(metrics.decode_tps));
  text("prompt-tps", number(metrics.prompt_tps));
  text("draft-rate", number(metrics.draft_acceptance_pct));
  text("draft-total", `${integer(metrics.draft_accepted_total)} / ${integer(metrics.draft_tokens_total)} accepted / drafted`);
  text("context-used", compact(metrics.context_high_water));
  text("context-total", `容量 ${integer(engine.context_size)} tokens · ${number(100 * metrics.context_high_water / engine.context_size)}%`);
  text("gpu-util", number(gpu.utilization_pct, 0));
  text("gpu-clock", `SM ${integer(gpu.clock_sm_mhz)} MHz · MEM ${integer(gpu.clock_memory_mhz)} MHz`);
  text("vram-used", number(gpu.memory_used_mib / 1024));
  text("vram-total", `总量 ${number(gpu.memory_total_mib / 1024)} GiB · ${number(100 * gpu.memory_used_mib / gpu.memory_total_mib)}%`);
  text("gpu-temp", number(gpu.temperature_c, 0));
  text("gpu-fan", `风扇 ${number(gpu.fan_pct, 0)}% · 显存控制器 ${number(gpu.memory_controller_pct, 0)}%`);
  text("gpu-power", number(gpu.power_w, 0));
  text("gpu-power-limit", `功耗上限 ${number(gpu.power_limit_w, 0)} W`);
  text("active-requests", integer(metrics.requests_processing ?? engine.active_slots));
  text("queued-requests", `/ ${integer(metrics.requests_deferred)} 排队`);
  text("slots-total", `${integer(engine.total_slots)} slots · ${integer(engine.active_slots)} active`);
  text("cpu-util", number(hardware.cpu_pct, 0));
  text("engine-cpu", `引擎进程 ${number(engine.cpu_pct)}% · ${integer(engine.threads)} threads`);
  text("ram-used", number(hardware.memory_used_gib));
  text("ram-total", `总量 ${number(hardware.memory_total_gib)} GiB · ${number(hardware.memory_pct)}%`);
  text("generated-total", compact(metrics.predicted_tokens_total));
  text("decode-calls", `${integer(metrics.decode_calls_total)} decode calls`);

  text("vram-chart-value", `${number(gpu.memory_used_mib / 1024)} GiB`);
  text("power-chart-value", `${number(gpu.power_w, 0)} W`);
  text("temp-chart-value", `${number(gpu.temperature_c, 0)} °C`);

  let intervalAcceptance = null;
  if (finite(metrics.draft_tokens_total) && finite(metrics.draft_accepted_total)) {
    if (previousDraft && metrics.draft_tokens_total >= previousDraft.draft) {
      const draftDelta = metrics.draft_tokens_total - previousDraft.draft;
      const acceptedDelta = metrics.draft_accepted_total - previousDraft.accepted;
      intervalAcceptance = draftDelta > 0 ? 100 * acceptedDelta / draftDelta : null;
    }
    previousDraft = { draft: metrics.draft_tokens_total, accepted: metrics.draft_accepted_total };
  }
  text("accept-chart-value", finite(intervalAcceptance) ? `${number(intervalAcceptance)}%` : "等待新草稿");

  samples.push({
    time: data.timestamp * 1000,
    decode: metrics.decode_tps,
    prefill: metrics.prompt_tps,
    gpu: gpu.utilization_pct,
    gpuMemory: gpu.memory_controller_pct,
    vram: finite(gpu.memory_used_mib) ? gpu.memory_used_mib / 1024 : null,
    power: gpu.power_w,
    temperature: gpu.temperature_c,
    cpu: hardware.cpu_pct,
    ram: hardware.memory_pct,
    acceptance: intervalAcceptance,
  });
  if (samples.length > maxSamples) samples.splice(0, samples.length - maxSamples);

  configRows("engine-config", [
    ["上下文容量", integer(engine.context_size)],
    ["并行槽位", integer(engine.total_slots)],
    ["模型量化", engine.model_ftype],
    ["KV cache", `${engine.kv_k || "--"} / ${engine.kv_v || "--"}`],
    ["投机解码", engine.spec_type],
    ["草稿长度", engine.draft_n ? `n = ${engine.draft_n}` : "--"],
    ["CPU MoE", engine.cpu_moe_layers ? `${engine.cpu_moe_layers} 层` : "--"],
    ["GPU MoE cache", engine.moe_cache_mib ? `${integer(Number(engine.moe_cache_mib))} MiB` : "--"],
    ["加载模式", engine.load_mode],
    ["Prompt tokens", integer(metrics.prompt_tokens_total)],
    ["缓存复用 tokens", integer(metrics.prompt_cached_total)],
  ]);
  configRows("hardware-config", [
    ["GPU", gpu.name],
    ["主机 CPU", hardware.cpu_name],
    ["逻辑处理器", integer(hardware.cpu_count)],
    ["显存频率", `${integer(gpu.clock_memory_mhz)} MHz`],
    ["引擎 RSS", `${number(engine.rss_mib / 1024)} GiB`],
    ["引擎线程", integer(engine.threads)],
    ["系统内存", `${number(hardware.memory_used_gib)} / ${number(hardware.memory_total_gib)} GiB`],
    ["看板运行", duration(data.monitor_uptime_s)],
  ]);

  const body = $("slots-body");
  body.replaceChildren();
  if (!engine.slots.length) {
    const row = body.insertRow();
    const cell = row.insertCell();
    cell.colSpan = 6;
    cell.textContent = online ? "没有可用槽位数据" : "引擎离线";
  }
  engine.slots.forEach(slot => {
    const row = body.insertRow();
    [slot.id, slot.processing ? "处理中" : "空闲", slot.task_id ?? "--", integer(slot.prompt_tokens), integer(slot.decoded), slot.speculative ? "DFlash2" : "关闭"].forEach((value, index) => {
      const cell = row.insertCell();
      cell.textContent = value;
      if (index === 1) cell.className = `state${slot.processing ? "" : " idle"}`;
    });
  });

  const notice = $("notice");
  if (!engine.metrics_enabled && online) {
    notice.textContent = "当前 llama-server 未开启 --metrics：硬件与配置正常显示，吞吐和 DFlash 统计将在服务按新脚本重启后提供。";
    notice.classList.remove("hidden");
  } else if (!online) {
    notice.textContent = "无法连接 llama-server。看板会继续重试；请确认 8082 服务已经启动。";
    notice.classList.remove("hidden");
  } else {
    notice.classList.add("hidden");
  }
  renderCharts();
}

function chart(id, series, options = {}) {
  const element = $(id);
  const width = element.clientWidth || 480;
  const height = element.clientHeight || 190;
  const margin = { left: 44, right: 12, top: 12, bottom: 24 };
  const innerWidth = Math.max(1, width - margin.left - margin.right);
  const innerHeight = Math.max(1, height - margin.top - margin.bottom);
  const allValues = samples.flatMap(sample => series.map(item => sample[item.key]).filter(finite));
  if (!allValues.length) {
    element.innerHTML = '<svg viewBox="0 0 480 190" preserveAspectRatio="none"><text class="empty" x="50%" y="50%" text-anchor="middle">等待指标数据</text></svg>';
    return;
  }
  const min = options.min ?? 0;
  const rawMax = options.max ?? Math.max(...allValues, 1) * 1.12;
  const max = rawMax > min ? rawMax : min + 1;
  const start = samples[0].time;
  const end = samples[samples.length - 1].time;
  const x = time => margin.left + (end === start ? innerWidth : (time - start) / (end - start) * innerWidth);
  const y = value => margin.top + innerHeight - (Math.max(min, Math.min(max, value)) - min) / (max - min) * innerHeight;
  const parts = [];
  for (let index = 0; index <= 4; index++) {
    const value = min + (max - min) * index / 4;
    const py = y(value);
    const label = options.percent ? `${Math.round(value)}%` : Math.abs(value) >= 100 ? Math.round(value) : value.toFixed(1);
    parts.push(`<line class="grid" x1="${margin.left}" y1="${py}" x2="${width - margin.right}" y2="${py}"/>`);
    parts.push(`<text class="axis-label" x="${margin.left - 7}" y="${py + 3}" text-anchor="end">${label}</text>`);
  }
  const timeLabel = time => new Date(time).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
  parts.push(`<text class="axis-label" x="${margin.left}" y="${height - 5}">${timeLabel(start)}</text>`);
  parts.push(`<text class="axis-label" x="${width - margin.right}" y="${height - 5}" text-anchor="end">${timeLabel(end)}</text>`);
  series.forEach((item, seriesIndex) => {
    let path = "";
    let drawing = false;
    samples.forEach(sample => {
      const value = sample[item.key];
      if (!finite(value)) { drawing = false; return; }
      path += `${drawing ? "L" : "M"}${x(sample.time).toFixed(2)},${y(value).toFixed(2)} `;
      drawing = true;
    });
    if (path && series.length === 1 && samples.length > 1) {
      const valid = samples.filter(sample => finite(sample[item.key]));
      const first = valid[0];
      const last = valid[valid.length - 1];
      parts.push(`<path d="${path}L${x(last.time)},${y(min)} L${x(first.time)},${y(min)} Z" fill="${item.color}" opacity=".07"/>`);
    }
    parts.push(`<path d="${path}" fill="none" stroke="${item.color}" stroke-width="${seriesIndex === 0 ? 1.8 : 1.5}" stroke-linejoin="round" stroke-linecap="round"/>`);
  });
  element.innerHTML = `<svg viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" role="img">${parts.join("")}</svg>`;
}

function renderCharts() {
  if (!samples.length) return;
  chart("throughput-chart", [{ key: "decode", color: "#56d89a" }, { key: "prefill", color: "#66a9ff" }]);
  chart("gpu-chart", [{ key: "gpu", color: "#56d89a" }, { key: "gpuMemory", color: "#4fd1d9" }], { max: 100, percent: true });
  chart("vram-chart", [{ key: "vram", color: "#f2bd61" }]);
  chart("host-chart", [{ key: "cpu", color: "#66a9ff" }, { key: "ram", color: "#ad8cff" }], { max: 100, percent: true });
  chart("accept-chart", [{ key: "acceptance", color: "#ad8cff" }], { max: 100, percent: true });
  chart("power-chart", [{ key: "power", color: "#f2bd61" }]);
  chart("temp-chart", [{ key: "temperature", color: "#ff7b72" }]);
}

function logLevel(line) {
  const value = line.toLowerCase();
  if (/\berror\b|\bfailed\b|\bexception\b|\bassert\b|segmentation fault/.test(value)) return "error";
  if (/\bwarn(?:ing)?\b|\bfallback\b/.test(value)) return "warn";
  if (/prompt time|eval time|tokens per second|prompt_per|predicted|draft|t\/s|tok\/s|decode time/.test(value)) return "perf";
  return "info";
}

function renderLogs() {
  const view = $("log-view");
  const level = $("log-level").value;
  const query = $("log-search").value.trim().toLowerCase();
  const filtered = logLines.filter(line => (level === "all" || logLevel(line) === level) && (!query || line.toLowerCase().includes(query)));
  view.replaceChildren();
  if (!filtered.length) {
    const empty = document.createElement("div");
    empty.className = "log-empty";
    empty.textContent = logLines.length ? "当前筛选条件下没有日志" : "暂无日志；引擎按新脚本重启后会写入控制台日志";
    view.appendChild(empty);
  } else {
    const fragment = document.createDocumentFragment();
    filtered.forEach((line, index) => {
      const row = document.createElement("div");
      const kind = logLevel(line);
      row.className = `log-line ${kind}`;
      const lineNumber = document.createElement("span");
      lineNumber.className = "line-no";
      lineNumber.textContent = index + 1;
      const content = document.createElement("span");
      content.textContent = line;
      row.append(lineNumber, content);
      fragment.appendChild(row);
    });
    view.appendChild(fragment);
  }
  text("log-count", `${filtered.length} / ${logLines.length} 行`);
  if ($("log-follow").checked) view.scrollTop = view.scrollHeight;
}

async function updateLogs() {
  const source = $("log-source").value;
  try {
    const response = await fetch(`/api/logs?source=${source}&lines=500`, { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    text("log-path", data.exists ? `${data.path} · ${(data.size / 1024).toFixed(1)} KiB` : `${data.path} · 文件尚未创建`);
    text("log-updated", data.modified ? `日志更新 ${new Date(data.modified * 1000).toLocaleTimeString("zh-CN", { hour12: false })}` : "等待日志");
    if (data.modified === logModified) return;
    logModified = data.modified;
    logLines = data.lines || [];
    if (clearMarker !== null) {
      if (data.modified === clearModified) {
        logLines = [];
      } else {
        const markerIndex = logLines.lastIndexOf(clearMarker);
        logLines = markerIndex >= 0 ? logLines.slice(markerIndex + 1) : logLines;
      }
    }
    renderLogs();
  } catch (error) {
    text("log-updated", `日志读取失败：${error.message}`);
  }
}

async function tick() {
  clearTimeout(timer);
  if (!paused) {
    await Promise.all([
      (async () => {
        try {
          const response = await fetch("/api/status", { cache: "no-store" });
          if (!response.ok) throw new Error(`HTTP ${response.status}`);
          update(await response.json());
        } catch (error) {
          setConnection(false, "看板采集中断");
        }
      })(),
      updateLogs(),
      updateExperiment(),
    ]);
  }
  timer = setTimeout(tick, Number($("refresh-rate").value));
}

$("pause").addEventListener("click", () => {
  paused = !paused;
  text("pause", paused ? "继续" : "暂停");
  if (!paused) tick();
});
$("refresh-rate").addEventListener("change", tick);
$("log-source").addEventListener("change", () => {
  logLines = [];
  logModified = undefined;
  clearMarker = null;
  clearModified = null;
  updateLogs();
});
["log-level", "log-search", "log-follow"].forEach(id => $(id).addEventListener("input", renderLogs));
$("log-clear").addEventListener("click", () => {
  clearMarker = logLines.length ? logLines[logLines.length - 1] : "";
  clearModified = logModified;
  logLines = [];
  renderLogs();
});
window.addEventListener("resize", renderCharts);
tick();
