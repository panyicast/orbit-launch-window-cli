/* Main interactive application controller for SMART Launch Window WebUI */

(function () {
  "use strict";

  const BJT_OFFSET_MS = 8 * 3600 * 1000;

  const state = {
    activeModule: "scan", // scan | constraints | network | diagnostics | exports
    tzMode: "bjt", // bjt | utc
    health: null,
    defaults: null,
    upstreamInfo: null,
    upstreamRuns: [],
    selectedUpstream: null,
    orbitPreview: null,
    config: null,
    scanResult: null,
    samplesCache: null,
    localArchives: [],
    isRunning: false,

    // UI sub-states
    paramSearch: "",
    dayFilter: "all",
    scanTableTab: "windows", // windows | samples | burns | bottlenecks
    sampleFilter: "all", // all | pass | fail
    selectedWindowIdx: 0,
    constraintSearch: "",
    mapLayers: { ground: true, relay: true, track: true, burns: true },
    diagEpochUtc: "",
    diagData: null,
    diagLoading: false,
    exportTab: "history", // history | results_csv | config_json
    exportSearch: "",
    inlinePreviewText: "",
  };

  /* ------------------------------------------------------------------
   * Helpers
   * ------------------------------------------------------------------ */
  const $ = (id) => document.getElementById(id);

  function esc(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function pad2(n) {
    return String(n).padStart(2, "0");
  }

  function utcToDisplay(utcStr, withSeconds = false) {
    if (!utcStr) return "--";
    const ms = Date.parse(utcStr);
    if (!Number.isFinite(ms)) return String(utcStr);
    const d = new Date(ms + (state.tzMode === "bjt" ? BJT_OFFSET_MS : 0));
    const base = `${d.getUTCFullYear()}-${pad2(d.getUTCMonth() + 1)}-${pad2(d.getUTCDate())} ${pad2(d.getUTCHours())}:${pad2(d.getUTCMinutes())}`;
    return withSeconds ? `${base}:${pad2(d.getUTCSeconds())}` : base;
  }

  function utcToInputLocal(utcStr) {
    const ms = Date.parse(utcStr || "");
    if (!Number.isFinite(ms)) return "";
    const d = new Date(ms + (state.tzMode === "bjt" ? BJT_OFFSET_MS : 0));
    return `${d.getUTCFullYear()}-${pad2(d.getUTCMonth() + 1)}-${pad2(d.getUTCDate())}T${pad2(d.getUTCHours())}:${pad2(d.getUTCMinutes())}`;
  }

  function inputLocalToUtc(val) {
    if (!val) return "";
    const msLocal = Date.parse(`${val}:00Z`);
    if (!Number.isFinite(msLocal)) return "";
    const msUtc = msLocal - (state.tzMode === "bjt" ? BJT_OFFSET_MS : 0);
    return new Date(msUtc).toISOString().replace(/\.\d{3}Z$/, "Z");
  }

  function formatBytes(b) {
    const n = Number(b) || 0;
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  }

  function toast(msg, kind = "info") {
    const c = $("toast-container");
    if (!c) return;
    const el = document.createElement("div");
    el.className = `toast toast-${kind}`;
    el.textContent = msg;
    c.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transition = "opacity 0.25s";
      setTimeout(() => el.remove(), 260);
    }, 3600);
  }

  async function apiGet(url) {
    const r = await fetch(url);
    const j = await r.json();
    if (!j.ok) throw new Error(j.error || `请求失败: ${url}`);
    return j.data;
  }

  async function apiPost(url, body) {
    const r = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    const j = await r.json();
    if (!j.ok) throw new Error(j.error || `请求失败: ${url}`);
    return j.data;
  }

  function allGroundStations() {
    if (!state.config) return [];
    return [
      ...(state.config.ground_station_presets || []).map((x, i) => ({ ...x, _bucket: "ground_station_presets", _idx: i })),
      ...(state.config.custom_ground_stations || []).map((x, i) => ({ ...x, _bucket: "custom_ground_stations", _idx: i })),
    ];
  }

  function allRelaySatellites() {
    if (!state.config) return [];
    return [
      ...(state.config.relay_satellite_presets || []).map((x, i) => ({ ...x, _bucket: "relay_satellite_presets", _idx: i })),
      ...(state.config.custom_relay_satellites || []).map((x, i) => ({ ...x, _bucket: "custom_relay_satellites", _idx: i })),
    ];
  }

  function resolveExprMin(expr) {
    if (typeof expr === "number" && Number.isFinite(expr)) return expr;
    const raw = String(expr ?? "").trim();
    const num = Number(raw);
    if (raw !== "" && Number.isFinite(num)) return num;
    const anchors = state.selectedUpstream?.maneuver_anchors || [];
    const map = {};
    anchors.forEach((a) => {
      map[`t${a.index}_start`] = a.start_min;
      map[`t${a.index}_end`] = a.end_min;
    });
    const m = raw.toLowerCase().match(/^(t\d+_(?:start|end))(?:\s*([+-])\s*(\d+(?:\.\d+)?))?$/);
    if (m && map[m[1]] !== undefined) {
      let val = map[m[1]];
      if (m[2] && m[3]) val += m[2] === "+" ? Number(m[3]) : -Number(m[3]);
      return val;
    }
    return null;
  }

  function getFidelitySummary(cfg) {
    const c = cfg || {};
    const shadowMap = {
      cylindrical: "圆柱地影",
      conical_umbra: "锥形本影",
      conical_penumbra: "锥形半影",
    };
    const shadowModel = c.shadow_model || "cylindrical";
    const tags = [];
    if (c.refine_window_boundaries) tags.push(`边界二分 ${c.boundary_refine_tol_s ?? 5}s`);
    if (shadowModel !== "cylindrical") tags.push(shadowMap[shadowModel] || shadowModel);
    if (c.use_oblate_earth_shadow) tags.push("WGS84 扁球地影");
    if (c.interpolate_shadow_boundaries) tags.push("过零插值地影");
    if (c.use_geodetic_station_normal) tags.push("地面站大地法向");
    if (c.check_relay_earth_occlusion) tags.push("中继地球遮挡");
    return {
      activeCount: tags.length,
      tags,
      isHighFidelity: tags.length > 0,
      shadowModel,
      shadowLabel: shadowMap[shadowModel] || "圆柱地影",
    };
  }

  function applyFidelityPreset(mode) {
    if (!state.config) return;
    if (mode === "hifi") {
      state.config.refine_window_boundaries = true;
      state.config.boundary_refine_tol_s = Number(state.config.boundary_refine_tol_s) || 5.0;
      state.config.shadow_model = "conical_penumbra";
      state.config.use_oblate_earth_shadow = true;
      state.config.interpolate_shadow_boundaries = true;
      state.config.use_geodetic_station_normal = true;
      state.config.check_relay_earth_occlusion = true;
      toast("已切换为全高保真物理与 5s 边界精化模式", "success");
    } else {
      state.config.refine_window_boundaries = false;
      state.config.shadow_model = "cylindrical";
      state.config.use_oblate_earth_shadow = false;
      state.config.interpolate_shadow_boundaries = false;
      state.config.use_geodetic_station_normal = false;
      state.config.check_relay_earth_occlusion = false;
      toast("已恢复标准 F4 物理口径", "info");
    }
    state.diagData = null;
    updateBadges();
    renderActiveModule();
  }

  function updateBadges() {
    const up = state.selectedUpstream;
    const bUp = $("badge-upstream");
    if (bUp) {
      if (up && up.source_kind === "upstream") {
        bUp.className = `pill ${up.hard_constraint_passed ? "pill-emerald" : "pill-amber"}`;
        bUp.innerHTML = `<span class="dot"></span>上游已同步 · ${up.hard_constraint_passed ? "硬约束通过" : "待复核"}`;
      } else if (up) {
        bUp.className = "pill pill-cyan";
        bUp.innerHTML = `<span class="dot"></span>使用${up.source_kind === "uploaded" ? "手动导入" : "内置F4"}数据`;
      } else {
        bUp.className = "pill pill-crimson";
        bUp.innerHTML = `<span class="dot"></span>未发现上游数据`;
      }
    }

    const bEng = $("badge-engine");
    if (bEng && state.health) {
      bEng.className = "pill pill-emerald";
      bEng.innerHTML = `<span class="dot"></span>引擎就绪 · NumPy ${esc(state.health.numpy_version || "")}`;
    }

    const gOn = allGroundStations().filter((x) => x.enabled).length;
    const rOn = allRelaySatellites().filter((x) => x.enabled).length;
    const cOn = (state.config?.constraint_rows || []).filter((x) => x.enabled !== false).length;

    const bNet = $("badge-network");
    if (bNet) bNet.textContent = `${gOn}站+${rOn}星`;
    const bFid = $("badge-fidelity");
    if (bFid) {
      const fid = getFidelitySummary(state.config);
      if (fid.isHighFidelity) {
        bFid.className = "pill pill-amber";
        bFid.innerHTML = `<span class="dot"></span>高保真 · ${fid.activeCount}项`;
        bFid.title = `已启用高精度选项：${fid.tags.join(" / ")}（点击管理）`;
      } else {
        bFid.className = "pill pill-cobalt";
        bFid.innerHTML = `标准物理`;
        bFid.title = "当前使用 F4 标准圆柱/地心口径（点击配置高精度选项）";
      }
    }
    const nbC = $("nav-badge-constraints");
    if (nbC) nbC.textContent = String(cOn);
    const nbN = $("nav-badge-network");
    if (nbN) nbN.textContent = `${gOn}+${rOn}`;

    const railDot = $("rail-health-dot");
    if (railDot) {
      const ok = Boolean(state.upstreamInfo?.upstream_available);
      railDot.className = `pill ${ok ? "pill-emerald" : "pill-amber"}`;
      railDot.textContent = ok ? "已连接" : "预设模式";
    }

    const expCsvBtn = $("btn-quick-export-csv");
    if (expCsvBtn) expCsvBtn.disabled = !(state.scanResult && state.scanResult.results_csv);
  }

  function populateUpstreamSelect() {
    const sel = $("upstream-select");
    if (!sel) return;
    sel.innerHTML = state.upstreamRuns
      .map((r, i) => {
        const prefix = r.source_kind === "upstream" ? (i === 0 ? "上游最新: " : "上游历史: ") : r.source_kind === "uploaded" ? "手动导入: " : "";
        const shortId = r.run_id.length > 26 ? r.run_id.slice(0, 26) : r.run_id;
        return `<option value="${esc(r.dir)}">${esc(prefix + shortId)} (${r.maneuver_count}次点火)</option>`;
      })
      .join("");
    if (state.selectedUpstream) {
      sel.value = state.selectedUpstream.dir;
    }
  }

  async function selectUpstreamByDir(dirPath) {
    const found = state.upstreamRuns.find((r) => r.dir === dirPath) || state.upstreamRuns[0];
    if (!found) return;
    state.selectedUpstream = found;
    state.orbitPreview = null;
    state.diagData = null;
    updateBadges();
    populateUpstreamSelect();
    try {
      state.orbitPreview = await apiGet(`/api/upstream/orbit-preview?path=${encodeURIComponent(found.orbit_history_csv)}&max_points=850`);
    } catch (e) {
      console.warn("orbit preview failed:", e);
    }
    renderActiveModule();
  }

  /* ------------------------------------------------------------------
   * SSE Live Launch Window Scan
   * ------------------------------------------------------------------ */
  async function runScan() {
    if (state.isRunning) return;
    if (!state.selectedUpstream || !state.config) {
      toast("缺少上游变轨数据或扫描配置", "error");
      return;
    }

    state.isRunning = true;
    const runBtn = $("btn-run-scan");
    if (runBtn) runBtn.disabled = true;
    const strip = $("progress-strip");
    const pText = $("progress-text");
    const pFill = $("progress-bar-fill");
    const pPct = $("progress-pct");
    strip.classList.remove("hidden");
    pText.textContent = "正在启动发射窗口扫描...";
    pFill.style.width = "3%";
    pPct.textContent = "3%";

    try {
      const resp = await fetch("/api/run-stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          command: "launch_window",
          upstream_run_id: state.selectedUpstream.run_id,
          payload: {
            orbit_history_csv: state.selectedUpstream.orbit_history_csv,
            maneuver_strategy: state.selectedUpstream.maneuver_strategy,
            launch_window_config: state.config,
          },
        }),
      });

      if (!resp.ok || !resp.body) {
        const errText = await resp.text();
        throw new Error(errText || `HTTP ${resp.status}`);
      }

      const reader = resp.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buf = "";
      let finalResult = null;

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const parts = buf.split("\n\n");
        buf = parts.pop() || "";
        for (const chunk of parts) {
          let evName = "message";
          let dataLine = "";
          for (const line of chunk.split("\n")) {
            if (line.startsWith("event:")) evName = line.slice(6).trim();
            else if (line.startsWith("data:")) dataLine += line.slice(5).trim();
          }
          if (!dataLine) continue;
          const obj = JSON.parse(dataLine);
          if (evName === "progress") {
            const pct = obj.total > 0 ? Math.min(99, Math.round((obj.done * 100) / obj.total)) : 10;
            pText.textContent = obj.message || `扫描中 ${obj.done}/${obj.total}`;
            pFill.style.width = `${pct}%`;
            pPct.textContent = `${pct}%`;
          } else if (evName === "result") {
            if (!obj.ok) throw new Error(obj.error || "扫描计算失败");
            finalResult = obj.data;
          }
        }
      }

      if (!finalResult) throw new Error("未收到引擎返回结果");

      pFill.style.width = "100%";
      pPct.textContent = "100%";
      state.scanResult = finalResult;
      state.samplesCache = null;
      state.diagData = null;
      state.selectedWindowIdx = 0;
      state.dayFilter = "all";
      if (finalResult.windows?.length) {
        state.diagEpochUtc = finalResult.windows[0].window_start_utc;
      }

      await refreshLocalArchives();
      updateBadges();
      renderActiveModule();
      toast(`扫描完成：共检出 ${finalResult.windows.length} 个可行发射窗口（耗时 ${finalResult.elapsed_s}s）`, "success");
    } catch (err) {
      toast(`扫描失败：${err.message}`, "error");
    } finally {
      state.isRunning = false;
      if (runBtn) runBtn.disabled = false;
      setTimeout(() => strip.classList.add("hidden"), 700);
    }
  }

  async function refreshLocalArchives() {
    try {
      const data = await apiGet("/api/runs");
      state.localArchives = data.runs || [];
    } catch (e) {
      console.warn(e);
    }
  }

  async function ensureSamplesLoaded() {
    if (state.samplesCache || !state.scanResult?.samples_csv) return state.samplesCache;
    try {
      state.samplesCache = await apiGet(`/api/samples?path=${encodeURIComponent(state.scanResult.samples_csv)}&limit=4000`);
    } catch (e) {
      toast(`加载采样明细失败：${e.message}`, "error");
    }
    return state.samplesCache;
  }

  async function loadDiagnosticsForWindow(winIdx, customEpochUtc = "") {
    const wins = state.scanResult?.windows || [];
    if (!wins.length || !state.selectedUpstream) return;
    const idx = Math.max(0, Math.min(wins.length - 1, winIdx));
    state.selectedWindowIdx = idx;
    const win = wins[idx];
    const targetUtc = customEpochUtc || win.window_start_utc;
    state.diagEpochUtc = targetUtc;
    state.diagLoading = true;
    if (state.activeModule === "diagnostics") renderActiveModule();

    try {
      const data = await apiPost("/api/diagnose", {
        orbit_history_csv: state.selectedUpstream.orbit_history_csv,
        maneuver_strategy: state.selectedUpstream.maneuver_strategy,
        launch_window_config: state.config,
        launch_utc: targetUtc,
        window_start_utc: win.window_start_utc,
        window_end_utc: win.window_end_utc,
      });
      state.diagData = data;
    } catch (err) {
      toast(`单窗口诊断计算失败：${err.message}`, "error");
    } finally {
      state.diagLoading = false;
      if (state.activeModule === "diagnostics" || state.activeModule === "network") {
        renderActiveModule();
      }
    }
  }

  /* ------------------------------------------------------------------
   * Module 1: 发射窗口扫描主工作台
   * ------------------------------------------------------------------ */
  function renderModuleScan(stage) {
    const up = state.selectedUpstream;
    const cfg = state.config || {};
    const res = state.scanResult;
    const wins = res?.windows || [];
    const tzLabel = state.tzMode === "bjt" ? "北京时间" : "UTC";

    const maxDur = wins.length ? Math.max(...wins.map((w) => Number(w.duration_min) || 0)) : 0;
    const minDur = wins.length ? Math.min(...wins.map((w) => Number(w.duration_min) || 0)) : 0;
    const avgDur = wins.length ? wins.reduce((a, w) => a + (Number(w.duration_min) || 0), 0) / wins.length : 0;
    const firstSh = wins.length ? Math.max(...wins.map((w) => Number(w.first_orbit_shadow_min) || 0)) : 0;
    const maxLongSh = wins.length ? Math.max(...wins.map((w) => Number(w.window_start_longest_shadow_min) || 0)) : 0;
    const minTailSh = wins.length ? Math.min(...wins.map((w) => Number(w.window_end_longest_shadow_min) || 0)) : 0;
    const leadLim = wins.length ? wins[0].window_start_constraint : "--";
    const tailLim = wins.length ? wins[0].window_end_constraint : "--";

    // Extract distinct local dates from windows for Gantt day tabs
    const daySet = new Set();
    wins.forEach((w) => {
      const disp = utcToDisplay(w.window_start_utc);
      if (disp && disp.length >= 10) daySet.add(disp.slice(0, 10));
    });
    const days = Array.from(daySet).sort();

    const gOn = allGroundStations().filter((x) => x.enabled);
    const rOn = allRelaySatellites().filter((x) => x.enabled);
    const cRows = cfg.constraint_rows || [];
    const cOnCount = cRows.filter((x) => x.enabled !== false).length;

    stage.innerHTML = `
      <div class="split-workbench">
        <!-- Left Parameter Column -->
        <aside class="param-col">
          <div class="param-col-header">
            <span class="card-title">扫描与数据源配置</span>
            <span class="pill pill-cyan mono" style="font-size:10px;">${tzLabel}</span>
          </div>
          <div class="param-col-scroll">
            <!-- Card 1: Upstream Auto Sync -->
            <div class="upstream-box">
              <div class="row-gap" style="justify-content:space-between;">
                <span style="font-size:11.5px; font-weight:600; color:#38bdf8;">上游变轨数据接入（自动读取最新）</span>
                <button class="btn btn-xs" id="btn-open-upload">切换 / 上传</button>
              </div>
              <div class="upstream-id mono">${esc(up ? up.run_id : "未检测到上游算例")}</div>
              <div style="display:flex; justify-content:space-between; font-size:11px; color:#94a3b8;">
                <span>生成时间</span>
                <span class="mono">${esc(up ? up.generated_bj : "--")}</span>
              </div>
              ${
                up
                  ? `<div class="mini-kv-grid">
                      <div class="mini-kv"><span>入轨历元 T0</span><span class="mono">${esc((up.t0_epoch || "--").replace("T", " ").slice(0, 16))}Z</span></div>
                      <div class="mini-kv"><span>发射质量</span><span class="mono">${up.launch_mass_kg.toFixed(1)} kg</span></div>
                      <div class="mini-kv"><span>半长轴 a</span><span class="mono">${up.t0_orbit.a_km.toFixed(3)} km</span></div>
                      <div class="mini-kv"><span>偏心率 e</span><span class="mono">${up.t0_orbit.e.toFixed(6)}</span></div>
                      <div class="mini-kv"><span>轨道倾角 i</span><span class="mono">${up.t0_orbit.i_deg.toFixed(2)}°</span></div>
                      <div class="mini-kv"><span>变轨策略</span><span class="mono" style="color:#34d399;">${up.maneuver_count}次点火 (T1–T${up.maneuver_count})</span></div>
                    </div>
                    <div class="row-gap" style="padding-top:4px;">
                      <span class="pill pill-emerald mono" style="font-size:10px;">full_orbit_history.csv ✓</span>
                      <span class="pill pill-emerald mono" style="font-size:10px;">maneuver_strategy.json ✓</span>
                    </div>`
                  : `<div class="muted-note">请运行上游变轨策略或手动上传算例。</div>`
              }
            </div>

            <!-- Card 2: Scan Time Range -->
            <div class="card">
              <div class="card-header" style="padding:8px 11px;">
                <span class="card-title" style="font-size:12px;">扫描时间窗与发射参数</span>
                <span class="mono" style="font-size:10.5px; color:#64748b;">${tzLabel}</span>
              </div>
              <div class="card-body" style="padding:10px 11px; display:flex; flex-direction:column; gap:8px;">
                <div class="field-group">
                  <label><span>扫描起始 (${tzLabel})</span></label>
                  <input id="inp-start-utc" type="datetime-local" class="mono" value="${esc(utcToInputLocal(cfg.start_utc))}" />
                </div>
                <div class="field-group">
                  <label><span>扫描结束 (${tzLabel})</span></label>
                  <input id="inp-end-utc" type="datetime-local" class="mono" value="${esc(utcToInputLocal(cfg.end_utc))}" />
                </div>
                <div class="field-group">
                  <label><span>火箭飞行时间 (入轨 T0 偏移)</span></label>
                  <div class="input-with-unit">
                    <input id="inp-rocket-s" type="number" step="0.001" class="input-num" value="${cfg.rocket_flight_time_s ?? 2134.412}" />
                    <span class="input-unit">s</span>
                  </div>
                </div>
                <div class="field-grid-2">
                  <div class="field-group">
                    <label><span>扫描步长</span></label>
                    <div class="input-with-unit">
                      <input id="inp-step-min" type="number" step="0.5" min="0.1" class="input-num" value="${cfg.sample_step_min ?? 2.0}" />
                      <span class="input-unit">min</span>
                    </div>
                  </div>
                  <div class="field-group">
                    <label><span>最短有效窗口</span></label>
                    <div class="input-with-unit">
                      <input id="inp-min-win" type="number" step="5" min="1" class="input-num" value="${cfg.min_window_duration_min ?? 60.0}" />
                      <span class="input-unit">min</span>
                    </div>
                  </div>
                </div>
              </div>
            </div>

            <!-- Card 3: Core Thresholds -->
            <div class="card">
              <div class="card-header" style="padding:8px 11px;">
                <span class="card-title" style="font-size:12px;">核心物理与几何阈值</span>
                <span style="font-size:10.5px; color:#38bdf8;">硬约束</span>
              </div>
              <div class="card-body" style="padding:10px 11px; display:flex; flex-direction:column; gap:8px;">
                <div class="field-grid-2">
                  <div class="field-group">
                    <label><span>第一圈结束</span></label>
                    <div class="input-with-unit">
                      <input id="inp-fo-end" type="number" step="10" class="input-num" value="${cfg.first_orbit_end_min ?? 500}" />
                      <span class="input-unit">min</span>
                    </div>
                  </div>
                  <div class="field-group">
                    <label><span>第一圈最长地影</span></label>
                    <div class="input-with-unit">
                      <input id="inp-fo-sh" type="number" step="1" class="input-num" value="${cfg.first_orbit_max_shadow_min ?? 45}" />
                      <span class="input-unit">min</span>
                    </div>
                  </div>
                  <div class="field-group">
                    <label><span>分离地影上限</span></label>
                    <div class="input-with-unit">
                      <input id="inp-sep-sh" type="number" step="1" class="input-num" value="${cfg.separation_shadow_max_min ?? 15}" />
                      <span class="input-unit">min</span>
                    </div>
                  </div>
                  <div class="field-group">
                    <label><span>点火太阳角上限</span></label>
                    <div class="input-with-unit">
                      <input id="inp-sun-max" type="number" step="1" class="input-num" value="${cfg.burn_sun_angle_max_deg ?? 90}" />
                      <span class="input-unit">deg</span>
                    </div>
                  </div>
                  <div class="field-group">
                    <label><span>地面最小仰角</span></label>
                    <div class="input-with-unit">
                      <input id="inp-gs-el" type="number" step="0.5" class="input-num" value="${cfg.ground_station_min_elevation_deg ?? 5}" />
                      <span class="input-unit">deg</span>
                    </div>
                  </div>
                  <div class="field-group">
                    <label><span>地面最大偏角</span></label>
                    <div class="input-with-unit">
                      <input id="inp-gs-th" type="number" step="1" class="input-num" value="${cfg.ground_station_max_theta_st_deg ?? 70}" />
                      <span class="input-unit">deg</span>
                    </div>
                  </div>
                </div>
                <div class="row-gap" style="justify-content:space-between; padding-top:4px;">
                  <span style="font-size:11.5px; color:#94a3b8;">太阳角基准轴</span>
                  <div class="seg-control" id="axis-toggle">
                    <button type="button" class="seg-btn ${cfg.burn_sun_axis === "plus_z" ? "active" : ""}" data-axis="plus_z">+Z 轴</button>
                    <button type="button" class="seg-btn ${cfg.burn_sun_axis === "minus_z" ? "active" : ""}" data-axis="minus_z">-Z 轴</button>
                  </div>
                </div>
              </div>
            </div>

            <!-- Card 4: High-Fidelity Physical & Boundary Refinement Models -->
            ${(() => {
              const fid = getFidelitySummary(cfg);
              const refineOn = Boolean(cfg.refine_window_boundaries);
              return `
            <div class="card" id="card-fidelity-controls">
              <div class="card-header" style="padding:8px 11px;">
                <span class="card-title" style="font-size:12px;">物理精度与边界精化</span>
                <span class="pill ${fid.isHighFidelity ? "pill-amber" : "pill-cobalt"}" style="padding:1px 7px; font-size:10px;">
                  ${fid.isHighFidelity ? `高保真 · ${fid.activeCount}项` : "标准 F4"}
                </span>
              </div>
              <div class="card-body" style="padding:10px 11px; display:flex; flex-direction:column; gap:7px;">
                <div class="fidelity-preset-bar">
                  <button type="button" class="btn btn-xs ${!fid.isHighFidelity ? "btn-primary" : ""}" id="btn-fid-standard">标准 F4 口径</button>
                  <button type="button" class="btn btn-xs ${fid.activeCount >= 5 ? "btn-primary" : ""}" id="btn-fid-hifi">一键全高保真</button>
                </div>

                <div class="field-group">
                  <label><span>地影几何模型</span><span class="mono" style="font-size:10px; color:#38bdf8;">${fid.shadowLabel}</span></label>
                  <div class="seg-control fidelity-seg-3" id="shadow-model-toggle">
                    <button type="button" class="seg-btn ${fid.shadowModel === "cylindrical" ? "active" : ""}" data-model="cylindrical" title="标准圆柱地影模型">圆柱</button>
                    <button type="button" class="seg-btn ${fid.shadowModel === "conical_umbra" ? "active" : ""}" data-model="conical_umbra" title="考虑太阳视半径 0.2666° 的锥形本影">锥形本影</button>
                    <button type="button" class="seg-btn ${fid.shadowModel === "conical_penumbra" ? "active" : ""}" data-model="conical_penumbra" title="考虑太阳视半径的锥形半影外包络（高轨远地点偏保守）">锥形半影</button>
                  </div>
                </div>

                <div class="mini-switch-row ${refineOn ? "active" : ""}" title="粗扫检出窗口后对前沿/后沿执行二分精化，兼顾速度与秒级精度">
                  <div class="mini-switch-info">
                    <span class="mini-switch-title">窗口边界二分精化</span>
                    <span class="mini-switch-sub">粗扫后秒级收敛前后沿</span>
                  </div>
                  <div class="row-gap" style="gap:6px;">
                    <div class="input-with-unit" style="width:66px; ${refineOn ? "" : "opacity:0.45;"}">
                      <input id="inp-refine-tol" type="number" step="1" min="0.5" class="input-num" style="padding:2px 20px 2px 6px; font-size:11px;" value="${cfg.boundary_refine_tol_s ?? 5.0}" ${refineOn ? "" : "disabled"} />
                      <span class="input-unit" style="font-size:10px; right:5px;">s</span>
                    </div>
                    <label class="switch">
                      <input type="checkbox" class="fid-switch" data-key="refine_window_boundaries" ${refineOn ? "checked" : ""} />
                      <span class="switch-slider"></span>
                    </label>
                  </div>
                </div>

                ${[
                  {
                    key: "use_oblate_earth_shadow",
                    title: "WGS84 扁球地影",
                    sub: "极半径扁率修正 (~21.4 km)",
                    tip: "采用 WGS84 椭球地球模型计算地影与中继星地球遮挡",
                  },
                  {
                    key: "interpolate_shadow_boundaries",
                    title: "地影过零线性插值",
                    sub: "消除采样步长量化阶梯",
                    tip: "利用入影/出影边界过零插值计算精确连续地影时长",
                  },
                  {
                    key: "use_geodetic_station_normal",
                    title: "地面站 WGS84 大地法向",
                    sub: "修正中纬度 ~0.19° 仰角偏差",
                    tip: "使用椭球面大地天顶法向替代地心径向计算地面站仰角",
                  },
                  {
                    key: "check_relay_earth_occlusion",
                    title: "中继星地球遮挡检测",
                    sub: "过滤低轨背侧穿地假阳性",
                    tip: "检查航天器至 GEO 中继星视线线段是否穿过地球本体",
                  },
                ]
                  .map(
                    (sw) => `
                <div class="mini-switch-row ${cfg[sw.key] ? "active" : ""}" title="${sw.tip}">
                  <div class="mini-switch-info">
                    <span class="mini-switch-title">${sw.title}</span>
                    <span class="mini-switch-sub">${sw.sub}</span>
                  </div>
                  <label class="switch">
                    <input type="checkbox" class="fid-switch" data-key="${sw.key}" ${cfg[sw.key] ? "checked" : ""} />
                    <span class="switch-slider"></span>
                  </label>
                </div>`
                  )
                  .join("")}
              </div>
            </div>`;
            })()}

            <!-- Quick Links to Constraints & Network Modules -->
            <button class="accordion-btn" id="btn-jump-constraints">
              <span>约束规则表（${cOnCount}/${cRows.length} 启用）</span>
              <span style="color:#38bdf8; font-size:11px;">配置 →</span>
            </button>
            <button class="accordion-btn" id="btn-jump-network">
              <span>测控站网（${gOn.map((x) => LWCharts.cnStationName(x.name).replace("站", "")).join("/")} · ${rOn.map((x) => x.name).join("/")}）</span>
              <span style="color:#38bdf8; font-size:11px;">管理 →</span>
            </button>
          </div>
        </aside>

        <!-- Main Analytical Canvas -->
        <section class="main-canvas">
          <!-- 5 KPI Cards -->
          <div class="kpi-grid-5">
            <div class="kpi-card">
              <div class="kpi-top"><span class="kpi-label">检出可行窗口</span><span class="pill pill-emerald" style="padding:1px 6px; font-size:10px;">${wins.length ? "可行" : "待算"}</span></div>
              <div class="kpi-val mono" style="color:#34d399;">${wins.length}<span class="unit">个</span></div>
              <div class="kpi-sub">${wins.length ? `${days[0]?.slice(5) || ""} 至 ${days[days.length - 1]?.slice(5) || ""} · 共 ${days.length} 天` : "点击右上角开始扫描"}</div>
            </div>
            <div class="kpi-card">
              <div class="kpi-top"><span class="kpi-label">最长窗口宽度</span></div>
              <div class="kpi-val mono">${wins.length ? maxDur.toFixed(1) : "--"}<span class="unit">min</span></div>
              <div class="kpi-sub">${wins.length ? `最短 ${minDur.toFixed(1)} · 均宽 ${avgDur.toFixed(1)} min` : "要求 ≥ " + (cfg.min_window_duration_min ?? 60) + " min"}</div>
            </div>
            <div class="kpi-card">
              <div class="kpi-top"><span class="kpi-label">第一圈地影</span></div>
              <div class="kpi-val mono">${wins.length ? firstSh.toFixed(1) : "--"}<span class="unit">min</span></div>
              <div class="kpi-sub">硬约束上限 ≤ ${cfg.first_orbit_max_shadow_min ?? 45} min</div>
            </div>
            <div class="kpi-card">
              <div class="kpi-top"><span class="kpi-label">全轨最长地影</span></div>
              <div class="kpi-val mono">${wins.length ? maxLongSh.toFixed(1) : "--"}<span class="unit">min</span></div>
              <div class="kpi-sub">${wins.length ? `前沿 ${maxLongSh.toFixed(1)} · 后沿 ${minTailSh.toFixed(1)} min` : "扫描后自动统计"}</div>
            </div>
            <div class="kpi-card">
              <div class="kpi-top"><span class="kpi-label">主要边界限制</span><span class="mono" style="font-size:10.5px; color:#64748b;">${res ? res.samples_count.toLocaleString() + " 采样点" : "--"}</span></div>
              <div style="display:flex; flex-direction:column; gap:4px;">
                <span class="pill pill-amber" style="width:fit-content;">前沿: ${esc(leadLim)}</span>
                <span class="pill pill-crimson" style="width:fit-content;">后沿: ${esc(tailLim)}</span>
              </div>
            </div>
          </div>

          <!-- Multi-Row Constraint Feasibility Gantt Card -->
          <div class="card">
            <div class="card-header">
              <div class="row-gap">
                <span class="card-title">发射窗口与约束可行性甘特图</span>
                <div class="legend-row" style="margin-left:8px;">
                  <span class="legend-item"><span class="legend-swatch" style="background:#10b981;"></span>复合可行窗口</span>
                  <span class="legend-item"><span class="legend-swatch" style="background:#38bdf8;"></span>单约束满足</span>
                  <span class="legend-item"><span class="legend-swatch" style="background:#0e1525; border:1px solid #23304a;"></span>受限区间</span>
                </div>
              </div>
              <div class="row-gap">
                <div class="seg-control" id="gantt-day-tabs">
                  <button type="button" class="seg-btn ${state.dayFilter === "all" ? "active" : ""}" data-day="all">全周期</button>
                  ${days.map((d) => `<button type="button" class="seg-btn ${state.dayFilter === d ? "active" : ""}" data-day="${d}">${d.slice(5)}</button>`).join("")}
                </div>
                <button class="btn btn-xs" id="btn-export-gantt-svg" ${res ? "" : "disabled"}>导出 SVG</button>
              </div>
            </div>
            <div class="card-body" style="padding:10px 12px;">
              <div id="gantt-chart-box" class="chart-container"></div>
            </div>
          </div>

          <!-- Bottom Tabbed Table Card -->
          <div class="card">
            <div class="card-header">
              <div class="tab-bar" id="scan-table-tabs">
                <button class="tab-btn ${state.scanTableTab === "windows" ? "active" : ""}" data-tab="windows">可行发射窗口清单 (${wins.length})</button>
                <button class="tab-btn ${state.scanTableTab === "samples" ? "active" : ""}" data-tab="samples">采样明细 (${res ? res.samples_count.toLocaleString() : 0})</button>
                <button class="tab-btn ${state.scanTableTab === "burns" ? "active" : ""}" data-tab="burns">上游点火序列 (${up?.maneuver_anchors?.length || 0})</button>
                <button class="tab-btn ${state.scanTableTab === "bottlenecks" ? "active" : ""}" data-tab="bottlenecks">限制瓶颈统计</button>
              </div>
              <div class="row-gap">
                ${
                  res?.results_csv
                    ? `<a class="btn btn-xs" href="/api/download?path=${encodeURIComponent(res.results_csv)}">导出窗口 CSV</a>`
                    : ""
                }
                ${
                  res?.samples_csv
                    ? `<a class="btn btn-xs" href="/api/download?path=${encodeURIComponent(res.samples_csv)}">导出采样 CSV</a>`
                    : ""
                }
              </div>
            </div>
            <div class="card-body" style="padding:0;" id="scan-table-body"></div>
          </div>
        </section>
      </div>
    `;

    // Bind left config inputs
    const bindNum = (id, key) => {
      const el = $(id);
      if (el) {
        el.addEventListener("change", () => {
          const v = Number(el.value);
          if (Number.isFinite(v)) state.config[key] = v;
        });
      }
    };
    bindNum("inp-rocket-s", "rocket_flight_time_s");
    bindNum("inp-step-min", "sample_step_min");
    bindNum("inp-min-win", "min_window_duration_min");
    bindNum("inp-fo-end", "first_orbit_end_min");
    bindNum("inp-fo-sh", "first_orbit_max_shadow_min");
    bindNum("inp-sep-sh", "separation_shadow_max_min");
    bindNum("inp-sun-max", "burn_sun_angle_max_deg");
    bindNum("inp-gs-el", "ground_station_min_elevation_deg");
    bindNum("inp-gs-th", "ground_station_max_theta_st_deg");
    $("inp-refine-tol")?.addEventListener("change", (e) => {
      const v = Number(e.target.value);
      if (Number.isFinite(v) && v >= 0.5) {
        state.config.boundary_refine_tol_s = v;
        updateBadges();
      }
    });

    $("btn-fid-standard")?.addEventListener("click", () => applyFidelityPreset("standard"));
    $("btn-fid-hifi")?.addEventListener("click", () => applyFidelityPreset("hifi"));
    $("shadow-model-toggle")?.querySelectorAll(".seg-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.config.shadow_model = b.dataset.model;
        state.diagData = null;
        updateBadges();
        renderActiveModule();
      });
    });
    stage.querySelectorAll(".fid-switch").forEach((el) => {
      el.addEventListener("change", () => {
        state.config[el.dataset.key] = el.checked;
        state.diagData = null;
        updateBadges();
        renderActiveModule();
      });
    });

    $("inp-start-utc")?.addEventListener("change", (e) => {
      const u = inputLocalToUtc(e.target.value);
      if (u) state.config.start_utc = u;
    });
    $("inp-end-utc")?.addEventListener("change", (e) => {
      const u = inputLocalToUtc(e.target.value);
      if (u) state.config.end_utc = u;
    });
    $("axis-toggle")?.querySelectorAll(".seg-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.config.burn_sun_axis = b.dataset.axis;
        renderActiveModule();
      });
    });

    $("btn-open-upload")?.addEventListener("click", () => $("upload-modal").classList.remove("hidden"));
    $("btn-jump-constraints")?.addEventListener("click", () => switchModule("constraints"));
    $("btn-jump-network")?.addEventListener("click", () => switchModule("network"));
    $("btn-export-gantt-svg")?.addEventListener("click", downloadGanttSvg);

    $("gantt-day-tabs")?.querySelectorAll(".seg-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.dayFilter = b.dataset.day;
        renderActiveModule();
      });
    });

    $("scan-table-tabs")?.querySelectorAll(".tab-btn").forEach((b) => {
      b.addEventListener("click", async () => {
        state.scanTableTab = b.dataset.tab;
        if (state.scanTableTab === "samples" || state.scanTableTab === "bottlenecks") {
          await ensureSamplesLoaded();
        }
        renderScanTableBody();
        $("scan-table-tabs").querySelectorAll(".tab-btn").forEach((x) => x.classList.toggle("active", x.dataset.tab === state.scanTableTab));
      });
    });

    // Render Gantt chart
    LWCharts.renderGanttChart($("gantt-chart-box"), {
      ganttRows: res?.gantt_rows || [],
      windows: wins,
      scanStartUtc: res?.scan_start_utc,
      scanEndUtc: res?.scan_end_utc,
      tzMode: state.tzMode,
      dayFilter: state.dayFilter,
      selectedWindowIdx: state.selectedWindowIdx,
      onSelectWindow: (wIdx) => {
        state.selectedWindowIdx = wIdx;
        renderActiveModule();
      },
    });

    renderScanTableBody();
  }

  function renderScanTableBody() {
    const body = $("scan-table-body");
    if (!body) return;
    const wins = state.scanResult?.windows || [];
    const tzLabel = state.tzMode === "bjt" ? "北京时间" : "UTC";

    if (state.scanTableTab === "windows") {
      if (!wins.length) {
        body.innerHTML = `<div class="empty-box">暂无可行发射窗口结果。请点击「运行发射窗口扫描」。</div>`;
        return;
      }
      const showSec =
        Boolean(state.config?.refine_window_boundaries) ||
        wins.some(
          (w) =>
            (w.window_start_utc && !String(w.window_start_utc).endsWith(":00Z")) ||
            (w.window_end_utc && !String(w.window_end_utc).endsWith(":00Z"))
        );
      body.innerHTML = `
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>序号</th>
                <th>窗口前沿 (${tzLabel})</th>
                <th>窗口后沿 (${tzLabel})</th>
                <th class="num-col">长度 (min)</th>
                <th>入轨 T0 前沿 (${tzLabel})</th>
                <th class="num-col">第一圈地影</th>
                <th class="num-col">前沿/后沿最长地影</th>
                <th>前沿限制条件</th>
                <th>后沿限制条件</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              ${wins
                .map(
                  (w, i) => `
                <tr class="${i === state.selectedWindowIdx ? "selected-row" : ""}" data-widx="${i}">
                  <td class="mono" style="color:#34d399; font-weight:600;">W${i + 1}</td>
                  <td class="mono">${esc(utcToDisplay(w.window_start_utc, showSec))}</td>
                  <td class="mono">${esc(utcToDisplay(w.window_end_utc, showSec))}</td>
                  <td class="mono num-col" style="font-weight:600;">${Number(w.duration_min).toFixed(showSec ? 2 : 1)} min</td>
                  <td class="mono">${esc(utcToDisplay(w.t0_start_utc, showSec))}</td>
                  <td class="mono num-col">${Number(w.first_orbit_shadow_min).toFixed(1)} min</td>
                  <td class="mono num-col">${Number(w.window_start_longest_shadow_min).toFixed(1)} / ${Number(w.window_end_longest_shadow_min).toFixed(1)} min</td>
                  <td><span class="pill pill-amber">${esc(w.window_start_constraint)}</span></td>
                  <td><span class="pill pill-crimson">${esc(w.window_end_constraint)}</span></td>
                  <td><button class="btn btn-xs btn-primary btn-diag-win" data-widx="${i}">深度诊断</button></td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      `;
      body.querySelectorAll(".btn-diag-win").forEach((btn) => {
        btn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          const idx = Number(btn.dataset.widx);
          switchModule("diagnostics");
          loadDiagnosticsForWindow(idx);
        });
      });
      body.querySelectorAll("tbody tr").forEach((tr) => {
        tr.addEventListener("click", () => {
          state.selectedWindowIdx = Number(tr.dataset.widx);
          renderActiveModule();
        });
      });
      return;
    }

    if (state.scanTableTab === "burns") {
      const anchors = state.selectedUpstream?.maneuver_anchors || [];
      if (!anchors.length) {
        body.innerHTML = `<div class="empty-box">当前上游策略无点火记录。</div>`;
        return;
      }
      body.innerHTML = `
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>点火序号</th>
                <th class="num-col">起始时刻 Tn_start (min)</th>
                <th class="num-col">结束时刻 Tn_end (min)</th>
                <th class="num-col">点火时长 (min)</th>
                <th class="num-col">偏航角 Yaw (deg)</th>
                <th class="num-col">Delta (deg)</th>
                <th class="num-col">额定推力 (N)</th>
                <th class="num-col">主比冲 (s)</th>
              </tr>
            </thead>
            <tbody>
              ${anchors
                .map(
                  (a) => `
                <tr>
                  <td class="mono" style="color:#fbbf24; font-weight:600;">T${a.index}</td>
                  <td class="mono num-col">${a.start_min.toFixed(2)}</td>
                  <td class="mono num-col">${a.end_min.toFixed(2)}</td>
                  <td class="mono num-col">${a.duration_min.toFixed(2)}</td>
                  <td class="mono num-col">${a.yaw_angle_deg.toFixed(3)}°</td>
                  <td class="mono num-col">${a.delta_deg.toFixed(3)}°</td>
                  <td class="mono num-col">${a.thrust_n.toFixed(1)}</td>
                  <td class="mono num-col">${a.isp_s.toFixed(1)}</td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      `;
      return;
    }

    if (state.scanTableTab === "bottlenecks") {
      if (!state.samplesCache) {
        body.innerHTML = `<div class="empty-box">正在加载约束瓶颈统计...</div>`;
        ensureSamplesLoaded().then(renderScanTableBody);
        return;
      }
      const bns = state.samplesCache.bottlenecks || [];
      body.innerHTML = `
        <div class="table-wrap" style="padding:12px 14px;">
          ${
            bns.length
              ? bns
                  .map(
                    (b) => `
                <div style="display:flex; align-items:center; gap:12px; margin-bottom:8px;">
                  <span style="width:160px; font-size:12px; color:#f1f5f9;">${esc(b.name)}</span>
                  <div style="flex:1; height:10px; background:#0e1525; border-radius:999px; overflow:hidden; border:1px solid #23304a;">
                    <div style="width:${Math.min(100, b.ratio_pct)}%; height:100%; background:linear-gradient(90deg, #f59e0b, #f43f5e);"></div>
                  </div>
                  <span class="mono" style="width:120px; text-align:right; font-size:11.5px; color:#94a3b8;">${b.count} 点 (${b.ratio_pct}%)</span>
                </div>`
                  )
                  .join("")
              : `<div class="empty-box">全部采样点均通过约束。</div>`
          }
        </div>
      `;
      return;
    }

    // samples tab
    if (!state.samplesCache) {
      body.innerHTML = `<div class="empty-box">正在加载全周期采样明细...</div>`;
      ensureSamplesLoaded().then(renderScanTableBody);
      return;
    }
    const allS = state.samplesCache.samples || [];
    const filtered = allS.filter((s) => (state.sampleFilter === "all" ? true : state.sampleFilter === "pass" ? s.ok : !s.ok));
    const shown = filtered.slice(0, 200);
    body.innerHTML = `
      <div style="display:flex; align-items:center; justify-content:space-between; padding:8px 12px; border-bottom:1px solid #23304a;">
        <div class="seg-control" id="sample-filter-seg">
          <button class="seg-btn ${state.sampleFilter === "all" ? "active" : ""}" data-sf="all">全部 (${allS.length})</button>
          <button class="seg-btn ${state.sampleFilter === "pass" ? "active" : ""}" data-sf="pass">仅可行 (${allS.filter((x) => x.ok).length})</button>
          <button class="seg-btn ${state.sampleFilter === "fail" ? "active" : ""}" data-sf="fail">仅受限 (${allS.filter((x) => !x.ok).length})</button>
        </div>
        <span class="muted-note">当前预览前 ${shown.length} / ${filtered.length} 条采样记录</span>
      </div>
      <div class="table-wrap" style="max-height:310px; overflow-y:auto;">
        <table class="data-table">
          <thead>
            <tr>
              <th>发射时刻 (${tzLabel})</th>
              <th>入轨 T0 (${tzLabel})</th>
              <th>状态</th>
              <th class="num-col">第一圈地影</th>
              <th class="num-col">最长地影</th>
              <th>首个受限约束</th>
            </tr>
          </thead>
          <tbody>
            ${shown
              .map(
                (s) => `
              <tr>
                <td class="mono">${esc(utcToDisplay(s.launch_utc))}</td>
                <td class="mono">${esc(utcToDisplay(s.t0_utc))}</td>
                <td><span class="pill ${s.ok ? "pill-emerald" : "pill-crimson"}">${s.ok ? "可行" : "受限"}</span></td>
                <td class="mono num-col">${s.first_orbit_shadow_min.toFixed(1)} min</td>
                <td class="mono num-col">${s.longest_shadow_min.toFixed(1)} min</td>
                <td>${s.failure ? `<span class="pill pill-amber">${esc(s.failure)}</span>` : `<span style="color:#64748b;">--</span>`}</td>
              </tr>`
              )
              .join("")}
          </tbody>
        </table>
      </div>
    `;
    body.querySelectorAll("#sample-filter-seg .seg-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.sampleFilter = b.dataset.sf;
        renderScanTableBody();
      });
    });
  }

  /* ------------------------------------------------------------------
   * Module 2: 约束矩阵配置
   * ------------------------------------------------------------------ */
  function renderModuleConstraints(stage) {
    const cfg = state.config || {};
    const rows = cfg.constraint_rows || [];
    const anchors = state.selectedUpstream?.maneuver_anchors || [];
    const q = state.constraintSearch.trim().toLowerCase();
    const filtered = rows
      .map((r, idx) => ({ r, idx }))
      .filter(({ r }) => !q || String(r.name || "").toLowerCase().includes(q) || String(r.condition_type || "").toLowerCase().includes(q));

    const typeOptions = [
      { v: "no_shadow", label: "无地影 (no_shadow)", pill: "pill-amber" },
      { v: "relay_visible", label: "中继星可见 (relay_visible)", pill: "pill-emerald" },
      { v: "ground_visible", label: "地面站可见 (ground_visible)", pill: "pill-cyan" },
      { v: "ground_or_relay_visible", label: "站/星任一可见", pill: "pill-cobalt" },
      { v: "theta_s", label: "点火太阳角 (theta_s)", pill: "pill-crimson" },
      { v: "inclination", label: "轨道倾角 (inclination)", pill: "pill-cobalt" },
    ];

    const gsList = allGroundStations();
    const rlList = allRelaySatellites();

    stage.innerHTML = `
      <section class="main-canvas">
        <!-- Upstream Anchor Strip -->
        <div class="anchor-strip">
          <div class="anchor-chips">
            <span class="card-title" style="font-size:12px;">上游变轨锚点</span>
            <span class="pill pill-cobalt mono">${esc(state.selectedUpstream?.run_id || "--")}</span>
            ${anchors
              .map(
                (a) =>
                  `<span class="pill pill-cyan mono" style="font-size:10.5px;">T${a.index}: ${a.start_min.toFixed(1)}–${a.end_min.toFixed(1)}m</span>`
              )
              .join("")}
          </div>
          <span class="muted-note">起止时刻支持 <code class="mono" style="color:#38bdf8;">T1_start</code> / <code class="mono" style="color:#38bdf8;">T1_end</code> 动态变量绑定</span>
        </div>

        <div class="grid-65-35">
          <!-- Left: Constraint Matrix + Global Switches -->
          <div style="display:flex; flex-direction:column; gap:14px; min-width:0;">
            <div class="card">
              <div class="card-header">
                <div class="row-gap">
                  <span class="card-title">分项约束规则矩阵</span>
                  <span class="pill pill-emerald mono">${rows.filter((x) => x.enabled !== false).length} / ${rows.length} 启用</span>
                </div>
                <div class="row-gap">
                  <input id="inp-c-search" type="text" placeholder="搜索约束名称或类型..." value="${esc(state.constraintSearch)}" style="width:170px; height:28px;" />
                  <button class="btn btn-sm" id="btn-add-constraint">+ 新增约束行</button>
                  <button class="btn btn-sm" id="btn-autogen-constraints">按上游点火自动生成</button>
                  <button class="btn btn-primary btn-sm" id="btn-apply-rescan">应用并重新扫描</button>
                </div>
              </div>
              <div class="table-wrap">
                <table class="data-table">
                  <thead>
                    <tr>
                      <th>启用</th>
                      <th>约束名称</th>
                      <th>起始 / 表达式</th>
                      <th>结束 / 表达式</th>
                      <th class="num-col">解析区间 (min)</th>
                      <th>约束类型</th>
                      <th>行阈值覆盖</th>
                      <th>测控范围</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    ${filtered
                      .map(({ r, idx }) => {
                        const sVal = resolveExprMin(r.start_min);
                        const eVal = resolveExprMin(r.end_min);
                        const resolvedStr = sVal !== null && eVal !== null ? `${sVal.toFixed(1)}–${eVal.toFixed(1)}` : "--";
                        const supportsThreshold = r.condition_type === "theta_s" || r.condition_type === "inclination";
                        const thVal = r.threshold === null || r.threshold === undefined || r.threshold === "" ? "" : String(r.threshold);
                        return `
                        <tr>
                          <td>
                            <label class="switch">
                              <input type="checkbox" class="c-toggle" data-idx="${idx}" ${r.enabled !== false ? "checked" : ""}/>
                              <span class="switch-slider"></span>
                            </label>
                          </td>
                          <td><input type="text" class="c-name" data-idx="${idx}" value="${esc(r.name)}" style="width:130px; padding:4px 6px;"/></td>
                          <td><input type="text" class="c-start mono" data-idx="${idx}" value="${esc(r.start_min)}" style="width:88px; padding:4px 6px; color:#7dd3fc;"/></td>
                          <td><input type="text" class="c-end mono" data-idx="${idx}" value="${esc(r.end_min)}" style="width:88px; padding:4px 6px; color:#7dd3fc;"/></td>
                          <td class="mono num-col" style="color:#94a3b8;">${resolvedStr}</td>
                          <td>
                            <select class="c-type" data-idx="${idx}" style="padding:4px 6px; font-size:11.5px;">
                              ${typeOptions.map((o) => `<option value="${o.v}" ${r.condition_type === o.v ? "selected" : ""}>${o.label}</option>`).join("")}
                            </select>
                          </td>
                          <td>
                            <input type="number" step="0.5" class="c-threshold mono" data-idx="${idx}" value="${esc(thVal)}" placeholder="${supportsThreshold ? "默认" : "--"}" ${supportsThreshold ? "" : "disabled"} style="width:68px; padding:4px 6px; font-size:11.5px; ${supportsThreshold ? "" : "opacity:0.4;"}" title="${supportsThreshold ? "留空则继承全局上限，填写数值则覆盖当前行上限 (°)" : "仅太阳角与倾角约束支持行级阈值覆盖"}" />
                          </td>
                          <td>
                            <select class="c-scope" data-idx="${idx}" style="padding:4px 6px; font-size:11.5px;">
                              <option value="all" ${(r.asset_scope || "all") === "all" ? "selected" : ""}>全部</option>
                              <option value="ground" ${r.asset_scope === "ground" ? "selected" : ""}>地面站</option>
                              <option value="relay" ${r.asset_scope === "relay" ? "selected" : ""}>中继星</option>
                            </select>
                          </td>
                          <td><button class="btn btn-xs btn-danger c-del" data-idx="${idx}">删除</button></td>
                        </tr>`;
                      })
                      .join("")}
                  </tbody>
                </table>
              </div>
            </div>

            <!-- Global Hard Constraint Switches -->
            <div class="card">
              <div class="card-header">
                <span class="card-title">全局硬约束开关与几何阈值</span>
                <span class="muted-note">与约束矩阵协同生效</span>
              </div>
              <div class="card-body">
                <div class="switch-grid">
                  ${[
                    { key: "require_first_orbit_shadow", title: "第一圈地影约束", sub: `≤ ${cfg.first_orbit_max_shadow_min ?? 45} min` },
                    { key: "require_no_shadow_period", title: "无地影段要求", sub: `${cfg.no_shadow_start_min ?? 45}–${cfg.no_shadow_end_min ?? 500} min` },
                    { key: "require_tracking_arc", title: "测控弧段时长", sub: `≥ ${cfg.tracking_min_duration_min ?? 150} min` },
                    { key: "require_remote_tracking", title: "远地点前后测控", sub: `前${cfg.remote_track_pre_min ?? 180}/后${cfg.remote_track_post_min ?? 60} min` },
                    { key: "require_separation_shadow", title: "星箭分离地影", sub: `≤ ${cfg.separation_shadow_max_min ?? 15} min` },
                    { key: "require_burn_sun_angle", title: "点火太阳角约束", sub: `≤ ${cfg.burn_sun_angle_max_deg ?? 90}° (${cfg.burn_sun_axis === "plus_z" ? "+Z" : "-Z"})` },
                    { key: "require_inclination_limit", title: "轨道倾角限制", sub: `≤ ${cfg.inclination_max_deg ?? 6.0}°` },
                  ]
                    .map(
                      (sw) => `
                    <div class="switch-card">
                      <div class="switch-card-info">
                        <span class="switch-card-title">${sw.title}</span>
                        <span class="switch-card-sub mono">${cfg[sw.key] ? "开启" : "关闭"} · ${sw.sub}</span>
                      </div>
                      <label class="switch">
                        <input type="checkbox" class="g-switch" data-key="${sw.key}" ${cfg[sw.key] ? "checked" : ""}/>
                        <span class="switch-slider"></span>
                      </label>
                    </div>`
                    )
                    .join("")}
                </div>
              </div>
            </div>

            <!-- High-Fidelity Physical Model & Boundary Refinement Card -->
            ${(() => {
              const fid = getFidelitySummary(cfg);
              return `
            <div class="card">
              <div class="card-header">
                <div class="row-gap">
                  <span class="card-title">高保真物理模型与边界精化</span>
                  <span class="pill ${fid.isHighFidelity ? "pill-amber" : "pill-cobalt"} mono">${fid.isHighFidelity ? `已启用 ${fid.activeCount} 项` : "默认 F4 标准口径"}</span>
                </div>
                <div class="row-gap">
                  <button type="button" class="btn btn-xs ${!fid.isHighFidelity ? "btn-primary" : ""}" id="btn-c-fid-standard">恢复标准 F4</button>
                  <button type="button" class="btn btn-xs ${fid.activeCount >= 5 ? "btn-primary" : ""}" id="btn-c-fid-hifi">一键开启全高保真</button>
                </div>
              </div>
              <div class="card-body" style="display:flex; flex-direction:column; gap:10px;">
                <div class="row-gap" style="justify-content:space-between; flex-wrap:wrap;">
                  <div class="row-gap" style="gap:10px;">
                    <span style="font-size:12px; color:#cbd5e1; font-weight:500;">地影模型 (shadow_model)</span>
                    <div class="seg-control" id="c-shadow-model-toggle">
                      <button type="button" class="seg-btn ${fid.shadowModel === "cylindrical" ? "active" : ""}" data-model="cylindrical">圆柱 (默认)</button>
                      <button type="button" class="seg-btn ${fid.shadowModel === "conical_umbra" ? "active" : ""}" data-model="conical_umbra">锥形本影</button>
                      <button type="button" class="seg-btn ${fid.shadowModel === "conical_penumbra" ? "active" : ""}" data-model="conical_penumbra">锥形半影</button>
                    </div>
                  </div>
                  <div class="row-gap" style="gap:8px;">
                    <span style="font-size:12px; color:#94a3b8;">边界二分容差</span>
                    <div class="input-with-unit" style="width:82px; ${cfg.refine_window_boundaries ? "" : "opacity:0.45;"}">
                      <input id="inp-c-refine-tol" type="number" step="1" min="0.5" class="input-num" value="${cfg.boundary_refine_tol_s ?? 5.0}" ${cfg.refine_window_boundaries ? "" : "disabled"} />
                      <span class="input-unit">s</span>
                    </div>
                  </div>
                </div>
                <div class="switch-grid">
                  ${[
                    { key: "refine_window_boundaries", title: "窗口边界二分精化", sub: `±${cfg.boundary_refine_tol_s ?? 5}s 秒级前后沿` },
                    { key: "use_oblate_earth_shadow", title: "WGS84 扁球地影", sub: "地球扁率 1/298.257" },
                    { key: "interpolate_shadow_boundaries", title: "地影过零线性插值", sub: "消除离散步长阶梯误差" },
                    { key: "use_geodetic_station_normal", title: "地面站大地法向", sub: "修正中纬度 ~0.19° 仰角" },
                    { key: "check_relay_earth_occlusion", title: "中继星地球遮挡", sub: "过滤低轨背侧穿地可见" },
                  ]
                    .map(
                      (sw) => `
                    <div class="switch-card ${cfg[sw.key] ? "active-hi-fi" : ""}">
                      <div class="switch-card-info">
                        <span class="switch-card-title">${sw.title}</span>
                        <span class="switch-card-sub mono">${cfg[sw.key] ? "已开启" : "关闭"} · ${sw.sub}</span>
                      </div>
                      <label class="switch">
                        <input type="checkbox" class="c-fid-switch" data-key="${sw.key}" ${cfg[sw.key] ? "checked" : ""}/>
                        <span class="switch-slider"></span>
                      </label>
                    </div>`
                    )
                    .join("")}
                </div>
              </div>
            </div>`;
            })()}
          </div>

          <!-- Right: Longitude Strip + Quick Asset Toggles -->
          <div style="display:flex; flex-direction:column; gap:14px; min-width:0;">
            <div class="card">
              <div class="card-header">
                <span class="card-title">站星经度覆盖分布图</span>
                <button class="btn btn-xs" id="btn-goto-net-detail">详页 →</button>
              </div>
              <div class="card-body" style="padding:10px;">
                <div id="lon-strip-box"></div>
              </div>
            </div>

            <div class="card">
              <div class="card-header">
                <span class="card-title">地面测控站 (${gsList.filter((x) => x.enabled).length}/${gsList.length})</span>
                <span class="mono muted-note">El ≥ ${cfg.ground_station_min_elevation_deg ?? 5}°</span>
              </div>
              <div class="table-wrap">
                <table class="data-table">
                  <thead><tr><th>启用</th><th>站名</th><th class="num-col">经度</th><th class="num-col">纬度</th></tr></thead>
                  <tbody>
                    ${gsList
                      .map(
                        (g) => `
                      <tr>
                        <td>
                          <label class="switch">
                            <input type="checkbox" class="asset-toggle" data-bucket="${g._bucket}" data-idx="${g._idx}" ${g.enabled ? "checked" : ""}/>
                            <span class="switch-slider"></span>
                          </label>
                        </td>
                        <td>${esc(LWCharts.cnStationName(g.name))}</td>
                        <td class="mono num-col">${Number(g.longitude_deg).toFixed(2)}°E</td>
                        <td class="mono num-col">${Number(g.latitude_deg).toFixed(2)}°N</td>
                      </tr>`
                      )
                      .join("")}
                  </tbody>
                </table>
              </div>
            </div>

            <div class="card">
              <div class="card-header">
                <span class="card-title">天链中继星 (${rlList.filter((x) => x.enabled).length}/${rlList.length})</span>
                <span class="mono muted-note">|α|≤${cfg.relay_alpha_abs_max_deg ?? 20}° |β|≤${cfg.relay_beta_abs_max_deg ?? 40}°</span>
              </div>
              <div class="card-body" style="padding:10px;">
                <div class="field-grid-2">
                  ${rlList
                    .map(
                      (r) => `
                    <div class="switch-card">
                      <div class="switch-card-info">
                        <span class="switch-card-title mono">${esc(r.name)}</span>
                        <span class="switch-card-sub mono">${Number(r.longitude_deg).toFixed(1)}°E · GEO</span>
                      </div>
                      <label class="switch">
                        <input type="checkbox" class="asset-toggle" data-bucket="${r._bucket}" data-idx="${r._idx}" ${r.enabled ? "checked" : ""}/>
                        <span class="switch-slider"></span>
                      </label>
                    </div>`
                    )
                    .join("")}
                </div>
              </div>
            </div>

            <!-- High-Fidelity Physical Model & Boundary Refinement Card -->
            ${(() => {
              const fid = getFidelitySummary(cfg);
              return `
            <div class="card">
              <div class="card-header">
                <div class="row-gap">
                  <span class="card-title">高保真物理模型与边界精化</span>
                  <span class="pill ${fid.isHighFidelity ? "pill-amber" : "pill-cobalt"} mono">${fid.isHighFidelity ? `已启用 ${fid.activeCount} 项` : "默认 F4 标准口径"}</span>
                </div>
                <div class="row-gap">
                  <button type="button" class="btn btn-xs ${!fid.isHighFidelity ? "btn-primary" : ""}" id="btn-c-fid-standard">恢复标准 F4</button>
                  <button type="button" class="btn btn-xs ${fid.activeCount >= 5 ? "btn-primary" : ""}" id="btn-c-fid-hifi">一键开启全高保真</button>
                </div>
              </div>
              <div class="card-body" style="display:flex; flex-direction:column; gap:10px;">
                <div class="row-gap" style="justify-content:space-between; flex-wrap:wrap;">
                  <div class="row-gap" style="gap:10px;">
                    <span style="font-size:12px; color:#cbd5e1; font-weight:500;">地影模型 (shadow_model)</span>
                    <div class="seg-control" id="c-shadow-model-toggle">
                      <button type="button" class="seg-btn ${fid.shadowModel === "cylindrical" ? "active" : ""}" data-model="cylindrical">圆柱 (默认)</button>
                      <button type="button" class="seg-btn ${fid.shadowModel === "conical_umbra" ? "active" : ""}" data-model="conical_umbra">锥形本影</button>
                      <button type="button" class="seg-btn ${fid.shadowModel === "conical_penumbra" ? "active" : ""}" data-model="conical_penumbra">锥形半影</button>
                    </div>
                  </div>
                  <div class="row-gap" style="gap:8px;">
                    <span style="font-size:12px; color:#94a3b8;">边界二分容差</span>
                    <div class="input-with-unit" style="width:82px; ${cfg.refine_window_boundaries ? "" : "opacity:0.45;"}">
                      <input id="inp-c-refine-tol" type="number" step="1" min="0.5" class="input-num" value="${cfg.boundary_refine_tol_s ?? 5.0}" ${cfg.refine_window_boundaries ? "" : "disabled"} />
                      <span class="input-unit">s</span>
                    </div>
                  </div>
                </div>
                <div class="switch-grid">
                  ${[
                    { key: "refine_window_boundaries", title: "窗口边界二分精化", sub: `±${cfg.boundary_refine_tol_s ?? 5}s 秒级前后沿` },
                    { key: "use_oblate_earth_shadow", title: "WGS84 扁球地影", sub: "地球扁率 1/298.257" },
                    { key: "interpolate_shadow_boundaries", title: "地影过零线性插值", sub: "消除离散步长阶梯误差" },
                    { key: "use_geodetic_station_normal", title: "地面站大地法向", sub: "修正中纬度 ~0.19° 仰角" },
                    { key: "check_relay_earth_occlusion", title: "中继星地球遮挡", sub: "过滤低轨背侧穿地可见" },
                  ]
                    .map(
                      (sw) => `
                    <div class="switch-card ${cfg[sw.key] ? "active-hi-fi" : ""}">
                      <div class="switch-card-info">
                        <span class="switch-card-title">${sw.title}</span>
                        <span class="switch-card-sub mono">${cfg[sw.key] ? "已开启" : "关闭"} · ${sw.sub}</span>
                      </div>
                      <label class="switch">
                        <input type="checkbox" class="c-fid-switch" data-key="${sw.key}" ${cfg[sw.key] ? "checked" : ""}/>
                        <span class="switch-slider"></span>
                      </label>
                    </div>`
                    )
                    .join("")}
                </div>
              </div>
            </div>`;
            })()}
          </div>
        </div>
      </section>
    `;

    LWCharts.renderLongitudeStrip($("lon-strip-box"), gsList, rlList);

    $("inp-c-search")?.addEventListener("input", (e) => {
      state.constraintSearch = e.target.value;
      renderActiveModule();
    });
    $("btn-goto-net-detail")?.addEventListener("click", () => switchModule("network"));
    $("btn-apply-rescan")?.addEventListener("click", () => {
      switchModule("scan");
      runScan();
    });

    $("btn-add-constraint")?.addEventListener("click", () => {
      state.config.constraint_rows.push({
        enabled: true,
        name: `自定义约束 ${state.config.constraint_rows.length + 1}`,
        start_min: 0.0,
        end_min: 150.0,
        condition_type: "ground_visible",
        operator: "",
        threshold: null,
        asset_scope: "ground",
      });
      updateBadges();
      renderActiveModule();
    });

    $("btn-autogen-constraints")?.addEventListener("click", () => {
      const mvs = state.selectedUpstream?.maneuver_anchors || [];
      if (!mvs.length) return toast("当前上游策略无点火数据", "warn");
      const generated = [
        { enabled: true, name: "转移轨道", start_min: 15.0, end_min: 500.0, condition_type: "no_shadow", operator: "", threshold: null, asset_scope: "all" },
        { enabled: true, name: "一远点测控", start_min: 0.0, end_min: 150.0, condition_type: "relay_visible", operator: "", threshold: null, asset_scope: "relay" },
      ];
      mvs.forEach((m) => {
        if (m.index <= 4) {
          generated.push({
            enabled: true,
            name: `第${m.index}次点火测控`,
            start_min: Math.max(0, Math.round(m.start_min - 180)),
            end_min: Math.round(m.end_min + 60),
            condition_type: "ground_visible",
            operator: "",
            threshold: null,
            asset_scope: "ground",
          });
        }
        generated.push({
          enabled: true,
          name: `第${m.index}次点火太阳角`,
          start_min: `T${m.index}_start`,
          end_min: `T${m.index}_end`,
          condition_type: "theta_s",
          operator: "",
          threshold: null,
          asset_scope: "all",
        });
      });
      state.config.constraint_rows = generated;
      updateBadges();
      renderActiveModule();
      toast(`已按上游 ${mvs.length} 次点火自动生成 ${generated.length} 条约束规则`, "success");
    });

    stage.querySelectorAll(".c-toggle").forEach((el) =>
      el.addEventListener("change", () => {
        state.config.constraint_rows[Number(el.dataset.idx)].enabled = el.checked;
        updateBadges();
        renderActiveModule();
      })
    );
    stage.querySelectorAll(".c-name").forEach((el) =>
      el.addEventListener("change", () => (state.config.constraint_rows[Number(el.dataset.idx)].name = el.value))
    );
    stage.querySelectorAll(".c-start").forEach((el) =>
      el.addEventListener("change", () => {
        const raw = el.value.trim();
        const n = Number(raw);
        state.config.constraint_rows[Number(el.dataset.idx)].start_min = raw !== "" && Number.isFinite(n) ? n : raw;
        renderActiveModule();
      })
    );
    stage.querySelectorAll(".c-end").forEach((el) =>
      el.addEventListener("change", () => {
        const raw = el.value.trim();
        const n = Number(raw);
        state.config.constraint_rows[Number(el.dataset.idx)].end_min = raw !== "" && Number.isFinite(n) ? n : raw;
        renderActiveModule();
      })
    );
    stage.querySelectorAll(".c-type").forEach((el) =>
      el.addEventListener("change", () => {
        state.config.constraint_rows[Number(el.dataset.idx)].condition_type = el.value;
        renderActiveModule();
      })
    );
    stage.querySelectorAll(".c-threshold").forEach((el) =>
      el.addEventListener("change", () => {
        const raw = el.value.trim();
        const n = Number(raw);
        state.config.constraint_rows[Number(el.dataset.idx)].threshold = raw !== "" && Number.isFinite(n) ? n : null;
      })
    );
    stage.querySelectorAll(".c-scope").forEach((el) =>
      el.addEventListener("change", () => (state.config.constraint_rows[Number(el.dataset.idx)].asset_scope = el.value))
    );
    stage.querySelectorAll(".c-del").forEach((el) =>
      el.addEventListener("click", () => {
        state.config.constraint_rows.splice(Number(el.dataset.idx), 1);
        updateBadges();
        renderActiveModule();
      })
    );
    stage.querySelectorAll(".g-switch").forEach((el) =>
      el.addEventListener("change", () => {
        state.config[el.dataset.key] = el.checked;
        renderActiveModule();
      })
    );
    $("btn-c-fid-standard")?.addEventListener("click", () => applyFidelityPreset("standard"));
    $("btn-c-fid-hifi")?.addEventListener("click", () => applyFidelityPreset("hifi"));
    $("c-shadow-model-toggle")?.querySelectorAll(".seg-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.config.shadow_model = b.dataset.model;
        state.diagData = null;
        updateBadges();
        renderActiveModule();
      });
    });
    $("inp-c-refine-tol")?.addEventListener("change", (e) => {
      const v = Number(e.target.value);
      if (Number.isFinite(v) && v >= 0.5) {
        state.config.boundary_refine_tol_s = v;
        updateBadges();
        renderActiveModule();
      }
    });
    stage.querySelectorAll(".c-fid-switch").forEach((el) =>
      el.addEventListener("change", () => {
        state.config[el.dataset.key] = el.checked;
        state.diagData = null;
        updateBadges();
        renderActiveModule();
      })
    );
    stage.querySelectorAll(".asset-toggle").forEach((el) =>
      el.addEventListener("change", () => {
        state.config[el.dataset.bucket][Number(el.dataset.idx)].enabled = el.checked;
        updateBadges();
        renderActiveModule();
      })
    );
  }

  /* ------------------------------------------------------------------
   * Module 3: 测控站网管理
   * ------------------------------------------------------------------ */
  function renderModuleNetwork(stage) {
    const cfg = state.config || {};
    const gsList = allGroundStations();
    const rlList = allRelaySatellites();
    const gOn = gsList.filter((x) => x.enabled);
    const rOn = rlList.filter((x) => x.enabled);
    const passes = state.diagData?.tracking_passes || [];

    stage.innerHTML = `
      <section class="main-canvas">
        <!-- Top 4 KPIs -->
        <div class="kpi-grid-4">
          <div class="kpi-card">
            <div class="kpi-top"><span class="kpi-label">已启用地面测控站</span></div>
            <div class="kpi-val mono">${gOn.length} / ${gsList.length}</div>
            <div class="kpi-sub">${gOn.map((g) => LWCharts.cnStationName(g.name)).join(" · ") || "无"}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-top"><span class="kpi-label">已启用天链中继星</span></div>
            <div class="kpi-val mono">${rOn.length} / ${rlList.length}</div>
            <div class="kpi-sub">${rOn.map((r) => `${r.name} (${Number(r.longitude_deg).toFixed(1)}°E)`).join(" · ") || "无"}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-top"><span class="kpi-label">地面站几何门槛</span></div>
            <div class="kpi-val mono" style="color:#38bdf8;">≥ ${cfg.ground_station_min_elevation_deg ?? 5}°</div>
            <div class="kpi-sub">最大星下点偏角 θ_st ≤ ${cfg.ground_station_max_theta_st_deg ?? 70}°</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-top"><span class="kpi-label">天链天线包络</span></div>
            <div class="kpi-val mono" style="color:#34d399;">±${cfg.relay_alpha_abs_max_deg ?? 20}° / ±${cfg.relay_beta_abs_max_deg ?? 40}°</div>
            <div class="kpi-sub">中继偏角上限 θ_st ≤ ${cfg.relay_max_theta_st_deg ?? 80}°</div>
          </div>
        </div>

        <!-- Global Tracking Network & Orbit Ground Track Map -->
        <div class="card">
          <div class="card-header">
            <span class="card-title">全球测控站网覆盖与上游变轨星下点分布</span>
            <div class="row-gap">
              ${[
                { k: "ground", label: "地面站覆盖圈", cls: "pill-cyan" },
                { k: "relay", label: "天链覆盖带", cls: "pill-emerald" },
                { k: "track", label: "变轨星下点", cls: "pill-amber" },
                { k: "burns", label: "T1–T5 点火落点", cls: "pill-amber" },
              ]
                .map(
                  (l) =>
                    `<button class="btn btn-xs map-layer-btn ${state.mapLayers[l.k] ? "btn-primary" : ""}" data-layer="${l.k}">${l.label}</button>`
                )
                .join("")}
              <button class="btn btn-xs btn-primary" id="btn-net-rescan">保存并重算窗口</button>
            </div>
          </div>
          <div class="card-body" style="padding:10px 12px;">
            <div id="global-map-box"></div>
          </div>
        </div>

        <!-- Middle 50/50 Asset Ledgers -->
        <div class="grid-50-50">
          <!-- Ground Stations -->
          <div class="card">
            <div class="card-header">
              <span class="card-title">地面测控站台账 (${gOn.length}/${gsList.length} 启用)</span>
              <button class="btn btn-xs" id="btn-add-gs">+ 新增自定义地面站</button>
            </div>
            <div class="card-body" style="padding:10px 12px; display:flex; flex-direction:column; gap:10px;">
              <div class="field-grid-3">
                <div class="field-group">
                  <label>最小仰角</label>
                  <div class="input-with-unit">
                    <input id="net-gs-el" type="number" step="0.5" class="input-num" value="${cfg.ground_station_min_elevation_deg ?? 5}" />
                    <span class="input-unit">deg</span>
                  </div>
                </div>
                <div class="field-group">
                  <label>最大偏角 θ_st</label>
                  <div class="input-with-unit">
                    <input id="net-gs-th" type="number" step="1" class="input-num" value="${cfg.ground_station_max_theta_st_deg ?? 70}" />
                    <span class="input-unit">deg</span>
                  </div>
                </div>
                <div class="field-group">
                  <label>最短测控弧段</label>
                  <div class="input-with-unit">
                    <input id="net-gs-dur" type="number" step="5" class="input-num" value="${cfg.tracking_min_duration_min ?? 150}" />
                    <span class="input-unit">min</span>
                  </div>
                </div>
              </div>
              <div class="table-wrap">
                <table class="data-table">
                  <thead><tr><th>启用</th><th>站点名称</th><th class="num-col">经度 (°E)</th><th class="num-col">纬度 (°N)</th><th class="num-col">高程 (m)</th><th>操作</th></tr></thead>
                  <tbody>
                    ${gsList
                      .map(
                        (g) => `
                      <tr>
                        <td>
                          <label class="switch">
                            <input type="checkbox" class="net-asset-toggle" data-bucket="${g._bucket}" data-idx="${g._idx}" ${g.enabled ? "checked" : ""}/>
                            <span class="switch-slider"></span>
                          </label>
                        </td>
                        <td>${esc(LWCharts.cnStationName(g.name))} <span class="muted-note">(${esc(g.name)})</span></td>
                        <td class="mono num-col">${Number(g.longitude_deg).toFixed(2)}</td>
                        <td class="mono num-col">${Number(g.latitude_deg).toFixed(2)}</td>
                        <td class="mono num-col">${Number(g.altitude_m || 0).toFixed(1)}</td>
                        <td>${
                          g._bucket === "custom_ground_stations"
                            ? `<button class="btn btn-xs btn-danger net-del" data-bucket="${g._bucket}" data-idx="${g._idx}">删除</button>`
                            : `<span class="muted-note">预设</span>`
                        }</td>
                      </tr>`
                      )
                      .join("")}
                  </tbody>
                </table>
              </div>
            </div>
          </div>

          <!-- Relay Satellites -->
          <div class="card">
            <div class="card-header">
              <span class="card-title">天链中继星台账 (${rOn.length}/${rlList.length} 启用)</span>
              <button class="btn btn-xs" id="btn-add-rl">+ 新增自定义中继星</button>
            </div>
            <div class="card-body" style="padding:10px 12px; display:flex; flex-direction:column; gap:10px;">
              <div class="field-grid-3">
                <div class="field-group">
                  <label>|α| 上限</label>
                  <div class="input-with-unit">
                    <input id="net-rl-a" type="number" step="1" class="input-num" value="${cfg.relay_alpha_abs_max_deg ?? 20}" />
                    <span class="input-unit">deg</span>
                  </div>
                </div>
                <div class="field-group">
                  <label>|β| 上限</label>
                  <div class="input-with-unit">
                    <input id="net-rl-b" type="number" step="1" class="input-num" value="${cfg.relay_beta_abs_max_deg ?? 40}" />
                    <span class="input-unit">deg</span>
                  </div>
                </div>
                <div class="field-group">
                  <label>最大偏角 θ_st</label>
                  <div class="input-with-unit">
                    <input id="net-rl-th" type="number" step="1" class="input-num" value="${cfg.relay_max_theta_st_deg ?? 80}" />
                    <span class="input-unit">deg</span>
                  </div>
                </div>
              </div>
              <div class="table-wrap">
                <table class="data-table">
                  <thead><tr><th>启用</th><th>星号</th><th class="num-col">定点经度 (°E)</th><th class="num-col">轨道高度 (km)</th><th>操作</th></tr></thead>
                  <tbody>
                    ${rlList
                      .map(
                        (r) => `
                      <tr>
                        <td>
                          <label class="switch">
                            <input type="checkbox" class="net-asset-toggle" data-bucket="${r._bucket}" data-idx="${r._idx}" ${r.enabled ? "checked" : ""}/>
                            <span class="switch-slider"></span>
                          </label>
                        </td>
                        <td class="mono" style="font-weight:600;">${esc(r.name)}</td>
                        <td class="mono num-col">${Number(r.longitude_deg).toFixed(1)}</td>
                        <td class="mono num-col">${(Number(r.altitude_m || 35786000) / 1000).toFixed(0)}</td>
                        <td>${
                          r._bucket === "custom_relay_satellites"
                            ? `<button class="btn btn-xs btn-danger net-del" data-bucket="${r._bucket}" data-idx="${r._idx}">删除</button>`
                            : `<span class="muted-note">预设</span>`
                        }</td>
                      </tr>`
                      )
                      .join("")}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        </div>

        <!-- Bottom W1 Real Tracking Pass Schedule -->
        <div class="card">
          <div class="card-header">
            <span class="card-title">当前窗口测控可见弧段接力清单（实测物理计算）</span>
            <button class="btn btn-xs" id="btn-calc-passes" ${state.scanResult?.windows?.length ? "" : "disabled"}>刷新当前窗口可见性</button>
          </div>
          <div class="table-wrap">
            ${
              passes.length
                ? `<table class="data-table">
                    <thead><tr><th>主用测控站 / 中继星</th><th>任务弧段</th><th>AOS (BJT)</th><th>LOS (BJT)</th><th>几何实测</th><th class="num-col">时长 (min)</th><th>核验状态</th></tr></thead>
                    <tbody>
                      ${passes
                        .map(
                          (p) => `
                        <tr>
                          <td style="color:#7dd3fc; font-weight:500;">${esc(p.stations)}</td>
                          <td>${esc(p.phase)}</td>
                          <td class="mono">${esc(p.aos_bj)}</td>
                          <td class="mono">${esc(p.los_bj)}</td>
                          <td class="mono">${esc(p.metric)}</td>
                          <td class="mono num-col">${Number(p.duration_min).toFixed(1)}</td>
                          <td><span class="pill ${p.status_kind === "fail" ? "pill-crimson" : p.status_kind === "boundary" ? "pill-amber" : "pill-emerald"}">${p.status_kind === "fail" ? "不满足" : p.status_kind === "boundary" ? "边界通过" : "通过"}</span></td>
                        </tr>`
                        )
                        .join("")}
                    </tbody>
                  </table>`
                : `<div class="empty-box">${state.scanResult?.windows?.length ? "点击右上角「刷新当前窗口可见性」或进入「单窗口诊断分析」即可查看实测站星接力表。" : "请先运行发射窗口扫描。"}</div>`
            }
          </div>
        </div>
      </section>
    `;

    LWCharts.renderGlobalTrackingMap($("global-map-box"), {
      groundStations: gsList,
      relaySatellites: rlList,
      orbitPoints: state.orbitPreview?.points || [],
      burns: state.orbitPreview?.burns || [],
      layers: state.mapLayers,
    });

    stage.querySelectorAll(".map-layer-btn").forEach((b) =>
      b.addEventListener("click", () => {
        state.mapLayers[b.dataset.layer] = !state.mapLayers[b.dataset.layer];
        renderActiveModule();
      })
    );
    $("btn-net-rescan")?.addEventListener("click", () => {
      switchModule("scan");
      runScan();
    });
    $("btn-calc-passes")?.addEventListener("click", () => loadDiagnosticsForWindow(state.selectedWindowIdx));

    const bindN = (id, k) =>
      $(id)?.addEventListener("change", (e) => {
        const v = Number(e.target.value);
        if (Number.isFinite(v)) state.config[k] = v;
      });
    bindN("net-gs-el", "ground_station_min_elevation_deg");
    bindN("net-gs-th", "ground_station_max_theta_st_deg");
    bindN("net-gs-dur", "tracking_min_duration_min");
    bindN("net-rl-a", "relay_alpha_abs_max_deg");
    bindN("net-rl-b", "relay_beta_abs_max_deg");
    bindN("net-rl-th", "relay_max_theta_st_deg");

    stage.querySelectorAll(".net-asset-toggle").forEach((el) =>
      el.addEventListener("change", () => {
        state.config[el.dataset.bucket][Number(el.dataset.idx)].enabled = el.checked;
        updateBadges();
        renderActiveModule();
      })
    );
    stage.querySelectorAll(".net-del").forEach((el) =>
      el.addEventListener("click", () => {
        state.config[el.dataset.bucket].splice(Number(el.dataset.idx), 1);
        updateBadges();
        renderActiveModule();
      })
    );

    $("btn-add-gs")?.addEventListener("click", () => {
      const name = prompt("输入自定义地面测控站名称（例如：三亚站）:", "三亚站");
      if (!name) return;
      const lon = Number(prompt("输入经度 (°E):", "109.3"));
      const lat = Number(prompt("输入纬度 (°N):", "18.3"));
      if (!Number.isFinite(lon) || !Number.isFinite(lat)) return toast("经纬度格式无效", "error");
      state.config.custom_ground_stations = state.config.custom_ground_stations || [];
      state.config.custom_ground_stations.push({ enabled: true, name, longitude_deg: lon, latitude_deg: lat, altitude_m: 0.0, asset_type: "ground" });
      updateBadges();
      renderActiveModule();
    });

    $("btn-add-rl")?.addEventListener("click", () => {
      const name = prompt("输入自定义中继星代号（例如：TL2-7）:", "TL2-7");
      if (!name) return;
      const lon = Number(prompt("输入 GEO 定点经度 (°E):", "125.0"));
      if (!Number.isFinite(lon)) return toast("经度格式无效", "error");
      state.config.custom_relay_satellites = state.config.custom_relay_satellites || [];
      state.config.custom_relay_satellites.push({ enabled: true, name, longitude_deg: lon, latitude_deg: 0.0, altitude_m: 35786000.0, asset_type: "relay" });
      updateBadges();
      renderActiveModule();
    });

    // Auto-load real tracking passes if we have windows and haven't loaded diagData yet
    if (state.scanResult?.windows?.length && !state.diagData && !state.diagLoading) {
      loadDiagnosticsForWindow(state.selectedWindowIdx);
    }
  }

  /* ------------------------------------------------------------------
   * Module 4: 单窗口诊断分析
   * ------------------------------------------------------------------ */
  let _scrubTimer = null;

  function renderModuleDiagnostics(stage) {
    const wins = state.scanResult?.windows || [];
    if (!wins.length) {
      stage.innerHTML = `<section class="main-canvas"><div class="card"><div class="empty-box">暂无可行发射窗口可供诊断，请先在「发射窗口扫描」执行扫描。</div></div></section>`;
      return;
    }

    const idx = Math.max(0, Math.min(wins.length - 1, state.selectedWindowIdx));
    const win = wins[idx];
    const wsMs = Date.parse(win.window_start_utc);
    const weMs = Date.parse(win.window_end_utc);
    const midMs = Math.round((wsMs + weMs) / 2);
    const minSlideMs = wsMs - 60 * 60000;
    const maxSlideMs = weMs + 60 * 60000;
    const curMs = Date.parse(state.diagEpochUtc || win.window_start_utc) || wsMs;
    const d = state.diagData;
    const tzTag = state.tzMode === "bjt" ? "BJT" : "UTC";

    stage.innerHTML = `
      <section class="main-canvas">
        <!-- Two-Row Window Selector & Epoch Scrubber Card -->
        <div class="scrubber-card">
          <div class="scrubber-row">
            <div class="seg-control" id="diag-win-tabs">
              ${wins
                .map(
                  (w, i) =>
                    `<button class="seg-btn ${i === idx ? "active" : ""}" data-widx="${i}">W${i + 1} · ${utcToDisplay(w.window_start_utc).slice(5, 10)} (${Number(w.duration_min).toFixed(0)}m)</button>`
                )
                .join("")}
            </div>
            <div class="pill ${d ? (d.passed_count === d.total_constraints ? "pill-emerald" : "pill-amber") : "pill-cyan"} mono">
              <span class="dot"></span>
              发射时刻 ${esc(utcToDisplay(new Date(curMs).toISOString()))} ${tzTag} · 入轨 T0 ${d ? esc(utcToDisplay(d.t0_utc, true).slice(11)) : "--"} · ${d ? `${d.passed_count}/${d.total_constraints} 通过` : "计算中..."}
            </div>
          </div>
          <div class="scrubber-row">
            <div class="scrubber-track-wrap">
              <span class="mono muted-note">${LWCharts.fmtTs(minSlideMs, state.tzMode, false)}</span>
              <input id="diag-epoch-slider" class="scrubber-range" type="range" min="${minSlideMs}" max="${maxSlideMs}" step="120000" value="${Math.max(minSlideMs, Math.min(maxSlideMs, curMs))}" />
              <span class="mono muted-note">${LWCharts.fmtTs(maxSlideMs, state.tzMode, false)} ${tzTag}</span>
            </div>
            <div class="row-gap">
              <button class="btn btn-xs ${Math.abs(curMs - wsMs) < 90000 ? "btn-primary" : ""}" id="btn-snap-start">前沿 ${LWCharts.fmtTs(wsMs, state.tzMode, false)}</button>
              <button class="btn btn-xs ${Math.abs(curMs - midMs) < 90000 ? "btn-primary" : ""}" id="btn-snap-mid">中点 ${LWCharts.fmtTs(midMs, state.tzMode, false)}</button>
              <button class="btn btn-xs ${Math.abs(curMs - weMs) < 90000 ? "btn-primary" : ""}" id="btn-snap-end">后沿 ${LWCharts.fmtTs(weMs, state.tzMode, false)}</button>
            </div>
          </div>
        </div>

        <!-- 4 Diagnostic KPI Cards -->
        <div class="kpi-grid-4">
          <div class="kpi-card">
            <div class="kpi-top"><span class="kpi-label">窗口前沿边界瓶颈</span></div>
            <div><span class="pill pill-amber" style="font-size:12.5px;">${esc(win.window_start_constraint)}</span></div>
            <div class="kpi-sub">窗口开启：${esc(utcToDisplay(win.window_start_utc))} ${tzTag}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-top"><span class="kpi-label">窗口后沿边界瓶颈</span></div>
            <div><span class="pill pill-crimson" style="font-size:12.5px;">${esc(win.window_end_constraint)}</span></div>
            <div class="kpi-sub">窗口关闭：${esc(utcToDisplay(win.window_end_utc))} ${tzTag}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-top"><span class="kpi-label">当前时刻地影时长核验</span></div>
            <div class="kpi-val mono">${d ? `${d.first_orbit_shadow_min.toFixed(1)} / ${d.longest_shadow_min.toFixed(1)}` : "--"}<span class="unit">min</span></div>
            <div class="kpi-sub">第一圈 ≤ ${d ? d.first_orbit_max_shadow_min : 45} min · 全轨最长地影</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-top"><span class="kpi-label">点火太阳角最小裕度</span></div>
            <div class="kpi-val mono" style="color:${d && d.min_burn_sun_margin_deg < 0 ? "#fb7185" : "#34d399"};">${d ? (d.min_burn_sun_margin_deg >= 0 ? "+" : "") + d.min_burn_sun_margin_deg.toFixed(2) : "--"}<span class="unit">deg</span></div>
            <div class="kpi-sub">${d ? `${d.burn_sun_axis === "plus_z" ? "+Z" : "-Z"} 轴 · 上限 ≤ ${d.burn_sun_angle_max_deg}°` : "物理计算中..."}</div>
          </div>
        </div>

        <!-- Two-Column Sensitivity Charts -->
        <div class="grid-50-50">
          <div class="card">
            <div class="card-header">
              <span class="card-title">地影时长敏感性分析（窗口前后 ±60 min）</span>
              <div class="legend-row">
                <span class="legend-item"><span class="legend-swatch" style="background:#38bdf8;"></span>第一圈</span>
                <span class="legend-item"><span class="legend-swatch" style="background:#f59e0b;"></span>全轨最长</span>
                <span class="legend-item"><span class="legend-swatch" style="background:#10b981;"></span>可行窗</span>
              </div>
            </div>
            <div class="card-body" style="padding:10px 12px;"><div id="diag-eclipse-chart"></div></div>
          </div>

          <div class="card">
            <div class="card-header">
              <span class="card-title">点火弧段太阳角 θ_s 演化与上限</span>
              <span class="mono muted-note">实测 T1–T${state.selectedUpstream?.maneuver_count || 5} 峰值</span>
            </div>
            <div class="card-body" style="padding:10px 12px;"><div id="diag-sun-chart"></div></div>
          </div>
        </div>

        <!-- Full Mission Timeline + Arc-by-Arc Constraint Audit Table -->
        <div class="card">
          <div class="card-header">
            <span class="card-title">W${idx + 1}（${esc(utcToDisplay(new Date(curMs).toISOString()))} ${tzTag}）全任务周期测控与约束逐项审计</span>
            <span class="pill ${d && d.passed_count === d.total_constraints ? "pill-emerald" : "pill-amber"} mono">${d ? `${d.passed_count} / ${d.total_constraints} 满足` : "加载中..."}</span>
          </div>
          <div class="card-body" style="padding:10px 12px; display:flex; flex-direction:column; gap:12px;">
            <div id="diag-timeline-strip"></div>
            <div class="table-wrap">
              ${
                d?.audit_rows?.length
                  ? `<table class="data-table">
                      <thead>
                        <tr>
                          <th>约束项</th>
                          <th>任务弧段 (相对 T0)</th>
                          <th>北京时间区间</th>
                          <th>实测结果 / 主用站星</th>
                          <th>约束阈值</th>
                          <th class="num-col">裕度</th>
                          <th>核验状态</th>
                        </tr>
                      </thead>
                      <tbody>
                        ${d.audit_rows
                          .map(
                            (r) => `
                          <tr>
                            <td style="font-weight:500; color:${r.status_kind === "fail" ? "#fb7185" : r.status_kind === "boundary" ? "#fbbf24" : "#f1f5f9"};">${esc(r.name)}</td>
                            <td class="mono">${esc(r.arc_range)}</td>
                            <td class="mono">${esc(r.bj_range)}</td>
                            <td class="mono">${esc(r.measured)}</td>
                            <td class="mono muted-note">${esc(r.threshold)}</td>
                            <td class="mono num-col" style="color:${r.status_kind === "fail" ? "#fb7185" : r.status_kind === "boundary" ? "#fbbf24" : "#34d399"};">${esc(r.margin)}</td>
                            <td><span class="pill ${r.status_kind === "fail" ? "pill-crimson" : r.status_kind === "boundary" ? "pill-amber" : "pill-emerald"}">${r.status_kind === "fail" ? "不满足" : r.status_kind === "boundary" ? "边界通过" : "通过"}</span></td>
                          </tr>`
                          )
                          .join("")}
                      </tbody>
                    </table>`
                  : `<div class="empty-box">${state.diagLoading ? "正在调用物理内核执行实时审计..." : "暂无审计数据"}</div>`
              }
            </div>
          </div>
        </div>
      </section>
    `;

    // Bind window tabs & scrubber
    $("diag-win-tabs")?.querySelectorAll(".seg-btn").forEach((b) =>
      b.addEventListener("click", () => loadDiagnosticsForWindow(Number(b.dataset.widx)))
    );
    $("btn-snap-start")?.addEventListener("click", () => loadDiagnosticsForWindow(idx, win.window_start_utc));
    $("btn-snap-mid")?.addEventListener("click", () => loadDiagnosticsForWindow(idx, new Date(midMs).toISOString().replace(/\.\d{3}Z$/, "Z")));
    $("btn-snap-end")?.addEventListener("click", () => loadDiagnosticsForWindow(idx, win.window_end_utc));

    $("diag-epoch-slider")?.addEventListener("input", (e) => {
      const targetUtc = new Date(Number(e.target.value)).toISOString().replace(/\.\d{3}Z$/, "Z");
      state.diagEpochUtc = targetUtc;
      clearTimeout(_scrubTimer);
      _scrubTimer = setTimeout(() => loadDiagnosticsForWindow(idx, targetUtc), 180);
    });

    if (d) {
      LWCharts.renderEclipseSensitivityChart($("diag-eclipse-chart"), {
        sweepPoints: d.sweep_points,
        windowStartUtc: win.window_start_utc,
        windowEndUtc: win.window_end_utc,
        currentLaunchUtc: d.launch_utc,
        maxShadowLimitMin: d.first_orbit_max_shadow_min,
        tzMode: state.tzMode,
      });
      LWCharts.renderSunAngleChart($("diag-sun-chart"), {
        sweepPoints: d.sweep_points,
        windowStartUtc: win.window_start_utc,
        windowEndUtc: win.window_end_utc,
        currentLaunchUtc: d.launch_utc,
        sunAngleLimitDeg: d.burn_sun_angle_max_deg,
        tzMode: state.tzMode,
      });
      LWCharts.renderMissionTimelineStrip($("diag-timeline-strip"), d.mission_timeline);
    } else if (!state.diagLoading) {
      loadDiagnosticsForWindow(idx);
    }
  }

  /* ------------------------------------------------------------------
   * Module 5: 导出与星历归档中心
   * ------------------------------------------------------------------ */
  function renderModuleExports(stage) {
    const res = state.scanResult;
    const up = state.selectedUpstream;
    const archives = state.localArchives || [];
    const q = state.exportSearch.trim().toLowerCase();
    const filteredArch = archives.filter(
      (a) => !q || a.run_id.toLowerCase().includes(q) || a.upstream_run_id.toLowerCase().includes(q)
    );

    const localFiles = [];
    if (res?.results_csv) {
      localFiles.push({
        ext: "CSV",
        cls: "",
        name: "launch_window_results.csv",
        desc: `可行发射窗口汇总表（${res.windows?.length || 0} 个窗口 · 含起止时刻、地影与前后沿限制）`,
        path: res.results_csv,
      });
    }
    if (res?.samples_csv) {
      localFiles.push({
        ext: "CSV",
        cls: "",
        name: "launch_window_samples.csv",
        desc: `全周期逐点采样明细（${res.samples_count || 0} 采样点 · 逐点约束布尔审计 JSON）`,
        path: res.samples_csv,
      });
    }
    if (res?.config_snapshot_json) {
      localFiles.push({
        ext: "JSON",
        cls: "ext-json",
        name: "launch_window_config_snapshot.json",
        desc: "标准化扫描参数、约束规则矩阵与测控站网配置快照（可复现）",
        path: res.config_snapshot_json,
      });
    }

    stage.innerHTML = `
      <section class="main-canvas">
        <!-- Top 4 KPIs -->
        <div class="kpi-grid-4">
          <div class="kpi-card">
            <div class="kpi-top"><span class="kpi-label">当前归档批次</span></div>
            <div class="kpi-val mono" style="font-size:15px; color:#38bdf8;">${esc(res?.run_id || "尚未运行扫描")}</div>
            <div class="kpi-sub">绑定上游 ${esc(res?.upstream_run_id || up?.run_id || "--")}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-top"><span class="kpi-label">本次扫描成果文件</span></div>
            <div class="kpi-val mono">${localFiles.length + (res ? 1 : 0)}<span class="unit">份</span></div>
            <div class="kpi-sub">CSV × 2 · JSON 快照 · 甘特图 SVG</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-top"><span class="kpi-label">上游关联星历与报告</span></div>
            <div class="kpi-val mono">${up?.files?.length || 0}<span class="unit">份</span></div>
            <div class="kpi-sub">轨道历表 · 变轨策略 · STK .e · Excel</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-top"><span class="kpi-label">本地历史归档</span></div>
            <div class="kpi-val mono">${archives.length}<span class="unit">次</span></div>
            <div class="kpi-sub">支持一键回载与 ZIP 整包下载</div>
          </div>
        </div>

        <!-- Middle 55/45 Export Cards -->
        <div class="grid-55-45">
          <!-- Left: Launch Window Outputs -->
          <div class="card">
            <div class="card-header">
              <span class="card-title">本次发射窗口扫描成果导出</span>
              <div class="row-gap">
                <button class="btn btn-xs" id="btn-open-local-dir" ${res?.run_id ? "" : "disabled"}>打开输出目录</button>
                ${
                  res?.run_id
                    ? `<a class="btn btn-xs btn-primary" href="/api/download-zip?run_id=${encodeURIComponent(res.run_id)}">打包下载 (.zip)</a>`
                    : ""
                }
              </div>
            </div>
            <div class="card-body">
              <div class="artifact-list">
                ${
                  localFiles.length
                    ? localFiles
                        .map(
                          (f) => `
                      <div class="artifact-row">
                        <div class="artifact-left">
                          <span class="file-ext-badge ${f.cls}">${f.ext}</span>
                          <div class="artifact-meta">
                            <div class="artifact-name mono">${esc(f.name)}</div>
                            <div class="artifact-desc">${esc(f.desc)}</div>
                          </div>
                        </div>
                        <div class="row-gap">
                          <button class="btn btn-xs btn-preview-file" data-path="${esc(f.path)}" data-name="${esc(f.name)}">预览</button>
                          <a class="btn btn-xs btn-primary" href="/api/download?path=${encodeURIComponent(f.path)}">下载</a>
                        </div>
                      </div>`
                        )
                        .join("") +
                      `<div class="artifact-row">
                        <div class="artifact-left">
                          <span class="file-ext-badge ext-svg">SVG</span>
                          <div class="artifact-meta">
                            <div class="artifact-name mono">launch_window_gantt_report.svg</div>
                            <div class="artifact-desc">多日发射窗口与分项约束可行性高分辨率矢量甘特图</div>
                          </div>
                        </div>
                        <div class="row-gap">
                          <button class="btn btn-xs btn-primary" id="btn-exp-svg">下载 SVG</button>
                        </div>
                      </div>`
                    : `<div class="empty-box">请先执行一次发射窗口扫描以生成成果文件。</div>`
                }
              </div>
            </div>
          </div>

          <!-- Right: Upstream Linked Artifacts -->
          <div class="card">
            <div class="card-header">
              <div>
                <span class="card-title">上游变轨策略关联数据源</span>
                <div class="mono muted-note" style="font-size:10.5px; margin-top:2px;">${esc(up ? up.run_id : "--")}</div>
              </div>
              <span class="pill pill-emerald" style="font-size:10.5px;">最新算例 · 已锁定</span>
            </div>
            <div class="card-body">
              <div class="artifact-list">
                ${
                  (up?.files || [])
                    .map((f) => {
                      const ext = (f.ext || "").replace(".", "").toUpperCase() || "FILE";
                      const cls = ext === "JSON" ? "ext-json" : ext === "XLSX" ? "ext-xlsx" : ext === "E" ? "ext-e" : "";
                      const isLoaded = f.name === "full_orbit_history.csv" || f.name === "maneuver_strategy.json";
                      const canPreview = ext === "CSV" || ext === "JSON" || ext === "E";
                      return `
                        <div class="artifact-row">
                          <div class="artifact-left">
                            <span class="file-ext-badge ${cls}">${esc(ext)}</span>
                            <div class="artifact-meta">
                              <div class="artifact-name mono">${esc(f.name)} ${isLoaded ? `<span class="pill pill-emerald" style="padding:0 6px; font-size:9.5px; margin-left:4px;">已加载 ✓</span>` : ""}</div>
                              <div class="artifact-desc mono">${formatBytes(f.size_bytes)}</div>
                            </div>
                          </div>
                          <div class="row-gap">
                            ${canPreview ? `<button class="btn btn-xs btn-preview-file" data-path="${esc(f.path)}" data-name="${esc(f.name)}">查看</button>` : ""}
                            <a class="btn btn-xs" href="/api/download?path=${encodeURIComponent(f.path)}">下载</a>
                          </div>
                        </div>`;
                    })
                    .join("") || `<div class="empty-box">未检测到上游文件。</div>`
                }
              </div>
            </div>
          </div>
        </div>

        <!-- Bottom Historical Archive Table -->
        <div class="card">
          <div class="card-header">
            <span class="card-title">历史发射窗口扫描归档记录 (${archives.length})</span>
            <input id="inp-exp-search" type="text" placeholder="搜索归档批次或上游算例..." value="${esc(state.exportSearch)}" style="width:220px; height:28px;" />
          </div>
          <div class="table-wrap">
            ${
              filteredArch.length
                ? `<table class="data-table">
                    <thead>
                      <tr>
                        <th>归档批次 ID</th>
                        <th>扫描时间 (BJT)</th>
                        <th>绑定上游变轨算例</th>
                        <th>跨度 / 步长</th>
                        <th class="num-col">检出窗口</th>
                        <th class="num-col">最长宽度</th>
                        <th>主要边界瓶颈</th>
                        <th>操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      ${filteredArch
                        .map((a) => {
                          const isCur = res && res.run_id === a.run_id;
                          return `
                          <tr class="${isCur ? "selected-row" : ""}">
                            <td class="mono" style="color:${isCur ? "#38bdf8" : "#f1f5f9"}; font-weight:600;">${esc(a.run_id)}</td>
                            <td class="mono">${esc(a.modified)}</td>
                            <td class="mono muted-note">${esc(a.upstream_run_id)}</td>
                            <td class="mono">${esc(a.scan_span_label)}</td>
                            <td class="mono num-col" style="color:#34d399;">${a.windows_count} 个</td>
                            <td class="mono num-col">${a.max_duration_min.toFixed(1)} min</td>
                            <td>${esc(a.bottleneck_summary)}</td>
                            <td class="row-gap">
                              ${
                                isCur
                                  ? `<span class="pill pill-cyan" style="padding:2px 7px;">当前</span>`
                                  : a.has_snapshot
                                  ? `<button class="btn btn-xs btn-reload-arch" data-runid="${esc(a.run_id)}">回载</button>`
                                  : ""
                              }
                              <a class="btn btn-xs" href="/api/download-zip?run_id=${encodeURIComponent(a.run_id)}">打包下载</a>
                            </td>
                          </tr>`;
                        })
                        .join("")}
                    </tbody>
                  </table>`
                : `<div class="empty-box">暂无历史归档记录。</div>`
            }
          </div>
        </div>
      </section>
    `;

    $("inp-exp-search")?.addEventListener("input", (e) => {
      state.exportSearch = e.target.value;
      renderActiveModule();
    });

    $("btn-open-local-dir")?.addEventListener("click", async () => {
      try {
        await apiPost("/api/open-dir", { run_id: res?.run_id || "" });
        toast("已在系统文件管理器中打开输出目录", "success");
      } catch (e) {
        toast(e.message, "error");
      }
    });

    $("btn-exp-svg")?.addEventListener("click", downloadGanttSvg);

    stage.querySelectorAll(".btn-preview-file").forEach((b) =>
      b.addEventListener("click", async () => {
        try {
          const data = await apiGet(`/api/preview?path=${encodeURIComponent(b.dataset.path)}&max_lines=160`);
          $("preview-modal-title").textContent = `${data.name} (${formatBytes(data.size_bytes)})`;
          $("preview-modal-pre").textContent = (data.lines || []).join("\n");
          $("preview-modal").classList.remove("hidden");
        } catch (e) {
          toast(`预览失败：${e.message}`, "error");
        }
      })
    );

    stage.querySelectorAll(".btn-reload-arch").forEach((b) =>
      b.addEventListener("click", async () => {
        try {
          const snap = await apiGet(`/api/runs/${encodeURIComponent(b.dataset.runid)}/load`);
          if (snap.result) {
            state.scanResult = snap.result;
            if (snap.result.config_normalized) state.config = JSON.parse(JSON.stringify(snap.result.config_normalized));
            state.samplesCache = null;
            state.diagData = null;
            state.selectedWindowIdx = 0;
            updateBadges();
            switchModule("scan");
            toast(`已回载归档批次 ${b.dataset.runid}`, "success");
          }
        } catch (e) {
          toast(`回载失败：${e.message}`, "error");
        }
      })
    );
  }

  function downloadGanttSvg() {
    let svg = LWCharts.getLastGanttSvg();
    if (!svg && state.scanResult?.gantt_rows?.length) {
      const tmp = document.createElement("div");
      tmp.style.width = "1280px";
      LWCharts.renderGanttChart(tmp, {
        ganttRows: state.scanResult.gantt_rows,
        windows: state.scanResult.windows || [],
        scanStartUtc: state.scanResult.scan_start_utc,
        scanEndUtc: state.scanResult.scan_end_utc,
        tzMode: state.tzMode,
        dayFilter: "all",
      });
      svg = LWCharts.getLastGanttSvg();
    }
    if (!svg) return toast("暂无可导出的甘特图", "warn");
    const blob = new Blob([svg], { type: "image/svg+xml;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `launch_window_gantt_${state.scanResult?.run_id || "report"}.svg`;
    a.click();
    URL.revokeObjectURL(url);
  }

  /* ------------------------------------------------------------------
   * Module Routing & Global Chrome Wiring
   * ------------------------------------------------------------------ */
  function switchModule(mod) {
    state.activeModule = mod;
    document.querySelectorAll("#nav-list .nav-item").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.module === mod);
    });
    renderActiveModule();
  }

  function renderActiveModule() {
    const stage = $("workspace-stage");
    if (!stage) return;
    if (state.activeModule === "scan") renderModuleScan(stage);
    else if (state.activeModule === "constraints") renderModuleConstraints(stage);
    else if (state.activeModule === "network") renderModuleNetwork(stage);
    else if (state.activeModule === "diagnostics") renderModuleDiagnostics(stage);
    else if (state.activeModule === "exports") renderModuleExports(stage);
  }

  function wireGlobalControls() {
    $("btn-toggle-rail")?.addEventListener("click", () => {
      $("nav-rail")?.classList.toggle("collapsed");
      setTimeout(renderActiveModule, 180);
    });

    document.querySelectorAll("#nav-list .nav-item").forEach((btn) => {
      btn.addEventListener("click", () => switchModule(btn.dataset.module));
    });

    $("upstream-select")?.addEventListener("change", (e) => selectUpstreamByDir(e.target.value));

    $("btn-refresh-upstream")?.addEventListener("click", async () => {
      try {
        const up = await apiGet("/api/upstream/runs");
        state.upstreamInfo = up;
        state.upstreamRuns = up.runs || [];
        if (up.latest) {
          await selectUpstreamByDir(up.latest.dir);
          toast(`已同步最新上游算例：${up.latest.run_id}`, "success");
        }
      } catch (e) {
        toast(`刷新上游失败：${e.message}`, "error");
      }
    });

    $("btn-preset-f4")?.addEventListener("click", () => {
      const baseDefaults = state.defaults?.launch_window || {};
      const f4 = state.defaults?.f4_preset?.launch_window;
      if (!f4) return toast("未找到 F4 预设", "warn");
      state.config = JSON.parse(JSON.stringify({ ...baseDefaults, ...f4 }));
      state.diagData = null;
      updateBadges();
      renderActiveModule();
      toast("已恢复 F4 发射窗口默认约束与站星配置", "success");
    });

    $("badge-fidelity")?.addEventListener("click", () => {
      if (state.activeModule === "scan") {
        $("card-fidelity-controls")?.scrollIntoView({ behavior: "smooth", block: "center" });
      } else {
        switchModule("constraints");
      }
    });

    $("tz-toggle")?.querySelectorAll(".seg-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.tzMode = b.dataset.tz;
        $("tz-toggle").querySelectorAll(".seg-btn").forEach((x) => x.classList.toggle("active", x.dataset.tz === state.tzMode));
        renderActiveModule();
      });
    });

    $("btn-run-scan")?.addEventListener("click", runScan);

    $("btn-quick-export-csv")?.addEventListener("click", () => {
      if (state.scanResult?.results_csv) {
        window.location.href = `/api/download?path=${encodeURIComponent(state.scanResult.results_csv)}`;
      }
    });

    // JSON modal
    $("btn-json-modal")?.addEventListener("click", () => {
      $("json-editor-textarea").value = JSON.stringify(state.config, null, 2);
      $("json-editor-error").textContent = "";
      $("json-modal").classList.remove("hidden");
    });
    $("btn-json-close")?.addEventListener("click", () => $("json-modal").classList.add("hidden"));
    $("btn-json-format")?.addEventListener("click", () => {
      try {
        $("json-editor-textarea").value = JSON.stringify(JSON.parse($("json-editor-textarea").value), null, 2);
        $("json-editor-error").textContent = "";
      } catch (e) {
        $("json-editor-error").textContent = `JSON 语法错误：${e.message}`;
      }
    });
    function applyValidatedConfigJson(rawText) {
      const parsed = JSON.parse(rawText);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        throw new Error("配置 JSON 顶层必须为对象");
      }
      const baseDefaults = state.defaults?.launch_window || {};
      state.config = JSON.parse(JSON.stringify({ ...baseDefaults, ...parsed }));
    }

    $("btn-json-apply")?.addEventListener("click", () => {
      try {
        applyValidatedConfigJson($("json-editor-textarea").value);
        $("json-modal").classList.add("hidden");
        updateBadges();
        renderActiveModule();
        toast("已应用 JSON 配置", "success");
      } catch (e) {
        $("json-editor-error").textContent = `JSON 配置无效：${e.message}`;
      }
    });

    // Import / Export JSON
    $("btn-import-json")?.addEventListener("click", () => $("file-import-json").click());
    $("file-import-json")?.addEventListener("change", async (e) => {
      const f = e.target.files?.[0];
      if (!f) return;
      try {
        applyValidatedConfigJson(await f.text());
        updateBadges();
        renderActiveModule();
        toast(`已导入配置：${f.name}`, "success");
      } catch (err) {
        toast(`导入失败：${err.message}`, "error");
      } finally {
        e.target.value = "";
      }
    });
    $("btn-export-json")?.addEventListener("click", () => {
      const blob = new Blob([JSON.stringify(state.config, null, 2)], { type: "application/json;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "launch_window_config.json";
      a.click();
      URL.revokeObjectURL(url);
    });

    // Upload upstream modal
    $("btn-upload-close")?.addEventListener("click", () => $("upload-modal").classList.add("hidden"));
    $("btn-upload-submit")?.addEventListener("click", async () => {
      const fCsv = $("input-upload-csv").files?.[0];
      const fJson = $("input-upload-strat").files?.[0];
      if (!fCsv || !fJson) {
        $("upload-error").textContent = "请同时选择 full_orbit_history.csv 和 maneuver_strategy.json";
        return;
      }
      try {
        $("upload-error").textContent = "";
        const csvText = await fCsv.text();
        const stratObj = JSON.parse(await fJson.text());
        const uploaded = await apiPost("/api/upload-upstream", {
          orbit_history_csv_text: csvText,
          maneuver_strategy: stratObj,
        });
        state.upstreamRuns.unshift(uploaded);
        $("upload-modal").classList.add("hidden");
        await selectUpstreamByDir(uploaded.dir);
        toast(`已导入并切换至自定义上游算例：${uploaded.run_id}`, "success");
      } catch (err) {
        $("upload-error").textContent = err.message;
      }
    });

    // Health & Preview modals
    $("btn-open-health")?.addEventListener("click", () => {
      const h = state.health || {};
      $("health-modal-body").innerHTML = `
        <div class="mini-kv-grid" style="border-top:none; padding-top:0; gap:10px 14px;">
          <div class="mini-kv"><span>引擎服务</span><span class="mono">${esc(h.service || "--")}</span></div>
          <div class="mini-kv"><span>Python / NumPy</span><span class="mono">${esc(h.python_version || "--")} / ${esc(h.numpy_version || "--")}</span></div>
          <div class="mini-kv"><span>上游项目目录</span><span class="mono" style="word-break:break-all;">${esc(h.upstream_project_dir || "--")}</span></div>
          <div class="mini-kv"><span>最新上游算例</span><span class="mono" style="color:#38bdf8;">${esc(h.latest_upstream_id || "--")}</span></div>
          <div class="mini-kv"><span>已发现上游算例数</span><span class="mono">${h.upstream_runs_count ?? 0} 个</span></div>
          <div class="mini-kv"><span>内置预设可用</span><span class="mono">${h.presets_available ? "是" : "否"}</span></div>
        </div>
      `;
      $("health-modal").classList.remove("hidden");
    });
    $("btn-health-close")?.addEventListener("click", () => $("health-modal").classList.add("hidden"));
    $("btn-preview-close")?.addEventListener("click", () => $("preview-modal").classList.add("hidden"));

    let resizeTimer = null;
    window.addEventListener("resize", () => {
      if (resizeTimer) clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        if (state.activeModule === "scan" || state.activeModule === "network" || state.activeModule === "diagnostics") {
          renderActiveModule();
        }
      }, 150);
    });
  }

  /* ------------------------------------------------------------------
   * Boot Sequence
   * ------------------------------------------------------------------ */
  async function boot() {
    wireGlobalControls();
    try {
      const [health, defaults, upstream, archives] = await Promise.all([
        apiGet("/api/health"),
        apiGet("/api/defaults"),
        apiGet("/api/upstream/runs"),
        apiGet("/api/runs"),
      ]);
      state.health = health;
      state.defaults = defaults;
      state.upstreamInfo = upstream;
      state.upstreamRuns = upstream.runs || [];
      state.localArchives = archives.runs || [];

      const baseDefaults = defaults?.launch_window || {};
      const f4Cfg = defaults?.f4_preset?.launch_window || baseDefaults;
      state.config = JSON.parse(JSON.stringify({ ...baseDefaults, ...f4Cfg }));

      if (upstream.latest) {
        await selectUpstreamByDir(upstream.latest.dir);
      } else {
        updateBadges();
        renderActiveModule();
      }

      // Auto-load latest local archive matching current upstream run, or auto-run initial scan once
      const matchingArch = state.localArchives.find(
        (a) => a.has_snapshot && state.selectedUpstream && a.upstream_run_id === state.selectedUpstream.run_id
      );
      if (matchingArch) {
        try {
          const snap = await apiGet(`/api/runs/${encodeURIComponent(matchingArch.run_id)}/load`);
          if (snap.result) {
            state.scanResult = snap.result;
            updateBadges();
            renderActiveModule();
            toast(`已自动载入上游最新算例的扫描结果（${snap.result.windows?.length || 0} 个窗口）`, "success");
            return;
          }
        } catch (e) {
          console.warn("auto-load archive failed:", e);
        }
      }

      // First launch with fresh upstream run: auto-run scan immediately so UI populates live data!
      if (state.selectedUpstream) {
        toast(`已自动关联上游最新变轨结果 ${state.selectedUpstream.run_id}，正在执行初始扫描...`, "info");
        await runScan();
      }
    } catch (err) {
      toast(`初始化失败：${err.message}`, "error");
    }
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
