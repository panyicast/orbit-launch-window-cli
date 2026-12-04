/* Zero-dependency interactive SVG chart suite for SMART Launch Window WebUI */

window.LWCharts = (function () {
  "use strict";

  const BJT_OFFSET_MS = 8 * 3600 * 1000;

  function pad2(n) {
    return String(n).padStart(2, "0");
  }

  function parseMs(utcStr) {
    if (!utcStr) return NaN;
    const ms = Date.parse(utcStr);
    return Number.isFinite(ms) ? ms : NaN;
  }

  function fmtTs(ms, tzMode, withDate = true) {
    if (!Number.isFinite(ms)) return "--";
    const d = new Date(ms + (tzMode === "bjt" ? BJT_OFFSET_MS : 0));
    const mm = pad2(d.getUTCMonth() + 1);
    const dd = pad2(d.getUTCDate());
    const hh = pad2(d.getUTCHours());
    const mi = pad2(d.getUTCMinutes());
    return withDate ? `${mm}-${dd} ${hh}:${mi}` : `${hh}:${mi}`;
  }

  function fmtFullTs(ms, tzMode) {
    if (!Number.isFinite(ms)) return "--";
    const d = new Date(ms + (tzMode === "bjt" ? BJT_OFFSET_MS : 0));
    return `${d.getUTCFullYear()}-${pad2(d.getUTCMonth() + 1)}-${pad2(d.getUTCDate())} ${pad2(d.getUTCHours())}:${pad2(d.getUTCMinutes())}`;
  }

  function escHtml(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function cnStationName(name) {
    const map = {
      "Xiamen Station": "厦门站",
      "Weinan Station": "渭南站",
      "Jiamusi Station": "佳木斯站",
      "Kashi Station": "喀什站",
    };
    return map[name] || name;
  }

  /* ------------------------------------------------------------------
   * 1. Multi-Row Constraint Feasibility Gantt Chart
   * ------------------------------------------------------------------ */
  let _lastGanttSvgMarkup = "";

  function renderGanttChart(container, opts) {
    if (!container) return;
    const {
      ganttRows = [],
      windows = [],
      scanStartUtc,
      scanEndUtc,
      tzMode = "bjt",
      dayFilter = "all",
      selectedWindowIdx = 0,
      onSelectWindow = null,
    } = opts || {};

    if (!ganttRows.length) {
      container.innerHTML = `<div class="empty-box">暂无扫描结果，请点击右上角「运行发射窗口扫描」开始计算。</div>`;
      _lastGanttSvgMarkup = "";
      return;
    }

    let minMs = parseMs(scanStartUtc);
    let maxMs = parseMs(scanEndUtc);
    if (!Number.isFinite(minMs) || !Number.isFinite(maxMs) || maxMs <= minMs) {
      container.innerHTML = `<div class="empty-box">时间范围无效。</div>`;
      return;
    }

    // Apply single-day zoom filter (in active timezone)
    if (dayFilter && dayFilter !== "all") {
      const offset = tzMode === "bjt" ? BJT_OFFSET_MS : 0;
      const dayStartLocal = Date.parse(`${dayFilter}T00:00:00Z`);
      if (Number.isFinite(dayStartLocal)) {
        const dayStartUtc = dayStartLocal - offset;
        const dayEndUtc = dayStartUtc + 24 * 3600 * 1000;
        minMs = Math.max(minMs, dayStartUtc);
        maxMs = Math.min(maxMs, dayEndUtc);
        if (maxMs <= minMs) {
          minMs = dayStartUtc;
          maxMs = dayEndUtc;
        }
      }
    }

    const spanMs = Math.max(60000, maxMs - minMs);
    const W = Math.max(760, container.clientWidth || 920);
    const leftPad = 152;
    const rightPad = 24;
    const topPad = 32;
    const bottomPad = 18;
    const rowH = 26;
    const plotW = W - leftPad - rightPad;
    const H = topPad + ganttRows.length * rowH + bottomPad;

    const xOf = (ms) => leftPad + ((Math.max(minMs, Math.min(maxMs, ms)) - minMs) / spanMs) * plotW;

    // Build evenly spaced X ticks (5 to 7 ticks)
    const tickCount = dayFilter === "all" ? 6 : 7;
    const ticks = [];
    for (let i = 0; i < tickCount; i++) {
      const ms = minMs + (spanMs * i) / (tickCount - 1);
      ticks.push({ ms, x: xOf(ms), label: fmtTs(ms, tzMode, dayFilter === "all") });
    }

    let svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${W} ${H}" width="100%" height="${H}" style="display:block; background:#0b111e; border-radius:8px;">`;

    // Vertical gridlines & tick labels
    ticks.forEach((tk, idx) => {
      const anchor = idx === 0 ? "start" : idx === ticks.length - 1 ? "end" : "middle";
      svg += `<line x1="${tk.x.toFixed(1)}" y1="${topPad - 4}" x2="${tk.x.toFixed(1)}" y2="${H - bottomPad}" stroke="#1f2c44" stroke-dasharray="3,4" stroke-width="1"/>`;
      svg += `<text x="${tk.x.toFixed(1)}" y="18" fill="#94a3b8" font-size="10.5" font-family="JetBrains Mono, monospace" text-anchor="${anchor}">${escHtml(tk.label)}</text>`;
    });

    // Subtle shaded vertical bands for feasible windows
    windows.forEach((w, wi) => {
      const ws = parseMs(w.window_start_utc);
      const we = parseMs(w.window_end_utc);
      if (we < minMs || ws > maxMs) return;
      const x1 = xOf(ws);
      const x2 = Math.max(x1 + 2, xOf(we));
      const isSel = wi === selectedWindowIdx;
      svg += `<rect x="${x1.toFixed(1)}" y="${topPad}" width="${(x2 - x1).toFixed(1)}" height="${ganttRows.length * rowH}" fill="${isSel ? "rgba(16,185,129,0.12)" : "rgba(16,185,129,0.05)"}" />`;
    });

    // Rows
    ganttRows.forEach((row, rIdx) => {
      const y = topPad + rIdx * rowH;
      const isComposite = row.status === "window" || rIdx === 0;
      const rowBg = isComposite ? "rgba(16, 185, 129, 0.08)" : rIdx % 2 === 1 ? "rgba(18, 26, 43, 0.55)" : "rgba(14, 21, 37, 0.35)";
      svg += `<rect x="4" y="${y}" width="${W - 8}" height="${rowH - 2}" rx="4" fill="${rowBg}" />`;

      // Shortened crisp label
      let cleanLabel = String(row.label || "");
      cleanLabel = cleanLabel.replace(/ - (无地影|中继星可见|地面站可见|地面站或中继星可见|太阳角|倾角)$/, "");
      svg += `<text x="12" y="${y + 16}" fill="${isComposite ? "#34d399" : "#cbd5e1"}" font-size="11.5" font-weight="${isComposite ? "600" : "400"}" font-family="Inter, Microsoft YaHei UI, sans-serif">${escHtml(cleanLabel)}</text>`;

      // Track baseline
      svg += `<rect x="${leftPad}" y="${y + 7}" width="${plotW}" height="10" rx="3" fill="#0e1525" stroke="#1e2b45" stroke-width="0.7"/>`;

      // Feasible bars
      const segs = row.segments || [];
      segs.forEach((seg) => {
        const sMs = parseMs(seg.start_utc);
        const eMs = parseMs(seg.end_utc);
        if (!Number.isFinite(sMs) || !Number.isFinite(eMs) || eMs < minMs || sMs > maxMs) return;
        const x1 = xOf(sMs);
        const x2 = Math.max(x1 + 3, xOf(eMs));
        const fill = isComposite ? "#10b981" : "#38bdf8";
        const opacity = isComposite ? "0.95" : "0.78";
        svg += `<rect class="gantt-seg" x="${x1.toFixed(1)}" y="${isComposite ? y + 5 : y + 7}" width="${(x2 - x1).toFixed(1)}" height="${isComposite ? 14 : 10}" rx="3" fill="${fill}" fill-opacity="${opacity}" />`;
      });
    });

    // Clickable window hitboxes on composite row
    windows.forEach((w, wi) => {
      const ws = parseMs(w.window_start_utc);
      const we = parseMs(w.window_end_utc);
      if (we < minMs || ws > maxMs) return;
      const x1 = xOf(ws);
      const x2 = Math.max(x1 + 6, xOf(we));
      const isSel = wi === selectedWindowIdx;
      svg += `<rect class="gantt-win-hit" data-widx="${wi}" x="${x1.toFixed(1)}" y="${topPad + 3}" width="${(x2 - x1).toFixed(1)}" height="${rowH - 6}" rx="4" fill="transparent" stroke="${isSel ? "#f1f5f9" : "transparent"}" stroke-width="1.5" style="cursor:pointer;"/>`;
    });

    // Interactive crosshair line (initially hidden)
    svg += `<line id="gantt-cursor-line" x1="${leftPad}" y1="${topPad - 2}" x2="${leftPad}" y2="${H - bottomPad}" stroke="#f1f5f9" stroke-width="1" stroke-dasharray="2,2" opacity="0"/>`;
    // Invisible overlay for mouse tracking
    svg += `<rect id="gantt-hover-area" x="${leftPad}" y="${topPad}" width="${plotW}" height="${ganttRows.length * rowH}" fill="transparent" style="cursor:crosshair;"/>`;
    svg += `</svg>`;

    _lastGanttSvgMarkup = svg;
    container.innerHTML = `${svg}<div class="chart-tooltip hidden" id="gantt-tooltip"></div>`;

    const svgEl = container.querySelector("svg");
    const cursorLine = container.querySelector("#gantt-cursor-line");
    const hoverArea = container.querySelector("#gantt-hover-area");
    const tooltip = container.querySelector("#gantt-tooltip");

    if (hoverArea && svgEl && cursorLine && tooltip) {
      hoverArea.addEventListener("mousemove", (ev) => {
        const rect = svgEl.getBoundingClientRect();
        const scaleX = W / Math.max(1, rect.width);
        const mx = (ev.clientX - rect.left) * scaleX;
        const clampedX = Math.max(leftPad, Math.min(leftPad + plotW, mx));
        cursorLine.setAttribute("x1", clampedX.toFixed(1));
        cursorLine.setAttribute("x2", clampedX.toFixed(1));
        cursorLine.setAttribute("opacity", "0.85");

        const curMs = minMs + ((clampedX - leftPad) / plotW) * spanMs;
        const tzTag = tzMode === "bjt" ? "BJT" : "UTC";

        // Check if inside a feasible window
        let hitWin = null;
        let hitWinIdx = -1;
        for (let i = 0; i < windows.length; i++) {
          const ws = parseMs(windows[i].window_start_utc);
          const we = parseMs(windows[i].window_end_utc);
          if (curMs >= ws && curMs <= we) {
            hitWin = windows[i];
            hitWinIdx = i;
            break;
          }
        }

        // Count passed constraints at curMs
        let passN = 0;
        const failedNames = [];
        for (let r = 1; r < ganttRows.length; r++) {
          const segs = ganttRows[r].segments || [];
          const ok = segs.some((s) => curMs >= parseMs(s.start_utc) && curMs <= parseMs(s.end_utc));
          if (ok) passN++;
          else failedNames.push(String(ganttRows[r].label || "").replace(/ - .*$/, ""));
        }
        const totalC = Math.max(0, ganttRows.length - 1);

        let html = `<div class="mono" style="color:#38bdf8; font-weight:600;">${fmtFullTs(curMs, tzMode)} ${tzTag}</div>`;
        if (hitWin) {
          html += `<div style="color:#34d399; margin-top:2px;">窗口 W${hitWinIdx + 1} · 可行 (${Number(hitWin.duration_min).toFixed(1)} min)</div>`;
          html += `<div class="mono" style="color:#cbd5e1; margin-top:2px;">第一圈地影 ${hitWin.first_orbit_shadow_min} min · 前沿 ${escHtml(hitWin.window_start_constraint)}</div>`;
        } else {
          html += `<div style="color:#fbbf24; margin-top:2px;">约束通过: ${passN} / ${totalC}</div>`;
          if (failedNames.length) {
            html += `<div style="color:#fda4af; margin-top:2px;">未满足: ${escHtml(failedNames.slice(0, 3).join("、"))}${failedNames.length > 3 ? " 等" : ""}</div>`;
          }
        }

        tooltip.innerHTML = html;
        tooltip.classList.remove("hidden");
        const localX = ev.clientX - rect.left;
        const localY = ev.clientY - rect.top;
        const flipLeft = localX > rect.width * 0.62;
        tooltip.style.left = flipLeft ? `${Math.max(8, localX - 240)}px` : `${localX + 14}px`;
        tooltip.style.top = `${Math.max(8, Math.min(rect.height - 86, localY - 10))}px`;
      });

      hoverArea.addEventListener("mouseleave", () => {
        cursorLine.setAttribute("opacity", "0");
        tooltip.classList.add("hidden");
      });

      hoverArea.addEventListener("click", (ev) => {
        if (!onSelectWindow) return;
        const rect = svgEl.getBoundingClientRect();
        const scaleX = W / Math.max(1, rect.width);
        const mx = (ev.clientX - rect.left) * scaleX;
        const curMs = minMs + ((mx - leftPad) / plotW) * spanMs;
        for (let i = 0; i < windows.length; i++) {
          const ws = parseMs(windows[i].window_start_utc);
          const we = parseMs(windows[i].window_end_utc);
          if (curMs >= ws - 15 * 60000 && curMs <= we + 15 * 60000) {
            onSelectWindow(i);
            return;
          }
        }
      });
    }
  }

  function getLastGanttSvg() {
    return _lastGanttSvgMarkup;
  }

  /* ------------------------------------------------------------------
   * 2. Compact Longitude Coverage Strip (Module 2)
   * ------------------------------------------------------------------ */
  function renderLongitudeStrip(container, groundStations, relaySatellites) {
    if (!container) return;
    const W = Math.max(320, container.clientWidth || 380);
    const H = 132;
    const padL = 24;
    const padR = 24;
    const plotW = W - padL - padR;
    const xLon = (lon) => padL + ((Math.max(-180, Math.min(180, Number(lon) || 0)) + 180) / 360) * plotW;

    let svg = `<svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" style="display:block; background:#0b111e; border-radius:8px;">`;
    [-180, -90, 0, 90, 180].forEach((deg) => {
      const x = xLon(deg);
      svg += `<line x1="${x.toFixed(1)}" y1="16" x2="${x.toFixed(1)}" y2="104" stroke="#1e2b45" stroke-dasharray="2,3"/>`;
      svg += `<text x="${x.toFixed(1)}" y="120" fill="#64748b" font-size="10" font-family="JetBrains Mono, monospace" text-anchor="middle">${deg > 0 ? "+" + deg : deg}°</text>`;
    });

    // Relay coverage bands (top lane y=36)
    (relaySatellites || []).forEach((r) => {
      const x = xLon(r.longitude_deg);
      if (r.enabled) {
        const bw = (70 / 360) * plotW;
        svg += `<rect x="${Math.max(padL, x - bw / 2).toFixed(1)}" y="26" width="${Math.min(bw, plotW).toFixed(1)}" height="22" rx="4" fill="rgba(16,185,129,0.18)" stroke="rgba(16,185,129,0.45)" stroke-width="1"/>`;
        svg += `<circle cx="${x.toFixed(1)}" cy="37" r="4" fill="#10b981"/>`;
        svg += `<text x="${x.toFixed(1)}" y="21" fill="#34d399" font-size="9.5" font-family="JetBrains Mono, monospace" text-anchor="middle">${escHtml(r.name)} (${Number(r.longitude_deg).toFixed(1)}°)</text>`;
      } else {
        svg += `<circle cx="${x.toFixed(1)}" cy="37" r="2.5" fill="#475569"/>`;
      }
    });

    // Ground stations (bottom lane y=78)
    (groundStations || []).forEach((g, idx) => {
      const x = xLon(g.longitude_deg);
      const shortNm = cnStationName(g.name).replace("站", "");
      if (g.enabled) {
        const rPx = (24 / 360) * plotW;
        svg += `<circle cx="${x.toFixed(1)}" cy="78" r="${rPx.toFixed(1)}" fill="rgba(56,189,248,0.14)" stroke="rgba(56,189,248,0.45)" stroke-width="1"/>`;
        svg += `<circle cx="${x.toFixed(1)}" cy="78" r="3.5" fill="#38bdf8"/>`;
        const dy = idx % 2 === 0 ? 96 : 64;
        svg += `<text x="${x.toFixed(1)}" y="${dy}" fill="#7dd3fc" font-size="9.5" font-family="Inter, sans-serif" text-anchor="middle">${escHtml(shortNm)}</text>`;
      } else {
        svg += `<circle cx="${x.toFixed(1)}" cy="78" r="2.5" fill="#475569"/>`;
      }
    });

    svg += `</svg>`;
    container.innerHTML = svg;
  }

  /* ------------------------------------------------------------------
   * 3. Equirectangular Global Tracking Network & Ground Track Map (Module 4)
   * ------------------------------------------------------------------ */
  function renderGlobalTrackingMap(container, opts) {
    if (!container) return;
    const {
      groundStations = [],
      relaySatellites = [],
      orbitPoints = [],
      burns = [],
      layers = { ground: true, relay: true, track: true, burns: true },
    } = opts || {};

    const W = Math.max(760, container.clientWidth || 980);
    const H = 310;
    const padL = 42;
    const padR = 20;
    const padT = 18;
    const padB = 26;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const xLon = (lon) => padL + ((Math.max(-180, Math.min(180, Number(lon) || 0)) + 180) / 360) * plotW;
    const yLat = (lat) => padT + ((65 - Math.max(-65, Math.min(65, Number(lat) || 0))) / 130) * plotH;

    let svg = `<svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" style="display:block; background:#09101d; border-radius:8px;">`;

    // Coordinate grid
    [-180, -120, -60, 0, 60, 120, 180].forEach((deg) => {
      const x = xLon(deg);
      svg += `<line x1="${x.toFixed(1)}" y1="${padT}" x2="${x.toFixed(1)}" y2="${H - padB}" stroke="#19253b" stroke-dasharray="3,4"/>`;
      svg += `<text x="${x.toFixed(1)}" y="${H - 8}" fill="#64748b" font-size="10" font-family="JetBrains Mono, monospace" text-anchor="middle">${deg === 0 ? "0°" : deg > 0 ? deg + "°E" : Math.abs(deg) + "°W"}</text>`;
    });
    [-60, -30, 0, 30, 60].forEach((lat) => {
      const y = yLat(lat);
      svg += `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="${lat === 0 ? "#243554" : "#19253b"}" stroke-dasharray="${lat === 0 ? "6,3" : "3,4"}"/>`;
      svg += `<text x="${padL - 6}" y="${(y + 3).toFixed(1)}" fill="#64748b" font-size="10" font-family="JetBrains Mono, monospace" text-anchor="end">${lat === 0 ? "0°" : lat > 0 ? lat + "°N" : Math.abs(lat) + "°S"}</text>`;
    });

    // Stylized simplified continent polygons (equirectangular lon/lat)
    const continents = [
      // Eurasia
      [[-10,36],[0,43],[10,54],[30,60],[60,62],[100,62],[140,56],[142,42],[122,38],[120,23],[108,20],[100,14],[78,8],[66,24],[45,14],[35,32],[24,38],[-10,36]],
      // Africa
      [[-17,15],[-5,35],[10,37],[32,31],[42,12],[51,11],[40,-15],[28,-33],[18,-34],[12,-15],[8,4],[-8,5],[-17,15]],
      // North America
      [[-160,60],[-130,55],[-124,40],[-110,23],[-88,15],[-80,25],[-70,44],[-58,52],[-85,62],[-135,64],[-160,60]],
      // South America
      [[-80,10],[-60,10],[-35,-6],[-42,-23],[-58,-38],[-68,-54],[-75,-45],[-72,-18],[-81,-4],[-80,10]],
      // Australia
      [[114,-22],[130,-12],[145,-15],[153,-28],[146,-38],[132,-32],[115,-34],[114,-22]],
    ];
    continents.forEach((poly) => {
      const pts = poly.map(([lo, la]) => `${xLon(lo).toFixed(1)},${yLat(la).toFixed(1)}`).join(" ");
      svg += `<polygon points="${pts}" fill="#141e30" stroke="#22324d" stroke-width="1"/>`;
    });

    // Layer: Relay satellite coverage bands
    if (layers.relay) {
      relaySatellites.forEach((r) => {
        const x = xLon(r.longitude_deg);
        const y = yLat(0);
        if (r.enabled) {
          const bw = (75 / 360) * plotW;
          const bh = (66 / 130) * plotH;
          svg += `<ellipse cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" rx="${(bw / 2).toFixed(1)}" ry="${(bh / 2).toFixed(1)}" fill="rgba(16,185,129,0.11)" stroke="rgba(16,185,129,0.45)" stroke-dasharray="4,3" stroke-width="1"/>`;
          svg += `<rect x="${(x - 4).toFixed(1)}" y="${(y - 4).toFixed(1)}" width="8" height="8" rx="1.5" fill="#10b981" stroke="#0b111e" stroke-width="1"/>`;
          svg += `<text x="${x.toFixed(1)}" y="${(y - 9).toFixed(1)}" fill="#34d399" font-size="10.5" font-weight="600" font-family="JetBrains Mono, monospace" text-anchor="middle">${escHtml(r.name)} (${Number(r.longitude_deg).toFixed(1)}°E)</text>`;
        } else {
          svg += `<rect x="${(x - 2.5).toFixed(1)}" y="${(y - 2.5).toFixed(1)}" width="5" height="5" fill="#475569"/>`;
          svg += `<text x="${x.toFixed(1)}" y="${(y + 13).toFixed(1)}" fill="#64748b" font-size="9" font-family="JetBrains Mono, monospace" text-anchor="middle">${escHtml(r.name)}</text>`;
        }
      });
    }

    // Layer: Orbit ground track (break polylines across antimeridian ±180°)
    if (layers.track && orbitPoints.length > 1) {
      let seg = [];
      const flushSeg = () => {
        if (seg.length > 1) {
          svg += `<polyline points="${seg.join(" ")}" fill="none" stroke="#f59e0b" stroke-width="1.3" stroke-opacity="0.72" stroke-dasharray="4,3"/>`;
        }
        seg = [];
      };
      for (let i = 0; i < orbitPoints.length; i++) {
        const p = orbitPoints[i];
        if (i > 0 && Math.abs(p.lon - orbitPoints[i - 1].lon) > 150) {
          flushSeg();
        }
        seg.push(`${xLon(p.lon).toFixed(1)},${yLat(p.lat).toFixed(1)}`);
      }
      flushSeg();
    }

    // Layer: Ground stations & visibility cones
    if (layers.ground) {
      groundStations.forEach((g) => {
        const x = xLon(g.longitude_deg);
        const y = yLat(g.latitude_deg);
        const cname = cnStationName(g.name);
        if (g.enabled) {
          const rx = (28 / 360) * plotW;
          const ry = (22 / 130) * plotH;
          svg += `<ellipse cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" rx="${rx.toFixed(1)}" ry="${ry.toFixed(1)}" fill="rgba(56,189,248,0.12)" stroke="rgba(56,189,248,0.55)" stroke-dasharray="3,2" stroke-width="1"/>`;
          svg += `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="4.2" fill="#38bdf8" stroke="#0b111e" stroke-width="1.2"/>`;
          svg += `<text x="${(x + 7).toFixed(1)}" y="${(y - 6).toFixed(1)}" fill="#e2e8f0" font-size="10.5" font-weight="600" font-family="Inter, Microsoft YaHei UI, sans-serif">${escHtml(cname)}</text>`;
        } else {
          svg += `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="3" fill="#475569"/>`;
          svg += `<text x="${(x + 6).toFixed(1)}" y="${(y + 3).toFixed(1)}" fill="#64748b" font-size="9.5" font-family="Inter, sans-serif">${escHtml(cname)} (停用)</text>`;
        }
      });
    }

    // Layer: T1–T5 Burn drop points
    if (layers.burns && burns.length) {
      burns.forEach((b) => {
        const x = xLon(b.lon);
        const y = yLat(b.lat);
        svg += `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="8" fill="#f59e0b" stroke="#0b111e" stroke-width="1.5"/>`;
        svg += `<text x="${x.toFixed(1)}" y="${(y + 3.3).toFixed(1)}" fill="#0b111e" font-size="9" font-weight="700" font-family="JetBrains Mono, monospace" text-anchor="middle">T${b.index}</text>`;
      });
    }

    svg += `</svg>`;
    container.innerHTML = svg;
  }

  /* ------------------------------------------------------------------
   * 4. Eclipse Duration Sensitivity Curve (Module 3 Left Chart)
   * ------------------------------------------------------------------ */
  function renderEclipseSensitivityChart(container, opts) {
    if (!container) return;
    const {
      sweepPoints = [],
      windowStartUtc,
      windowEndUtc,
      currentLaunchUtc,
      maxShadowLimitMin = 45.0,
      tzMode = "bjt",
    } = opts || {};

    if (!sweepPoints.length) {
      container.innerHTML = `<div class="empty-box">正在加载地影敏感性数据...</div>`;
      return;
    }

    const W = Math.max(420, container.clientWidth || 520);
    const H = 228;
    const padL = 44;
    const padR = 16;
    const padT = 18;
    const padB = 26;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const msArr = sweepPoints.map((p) => parseMs(p.launch_utc));
    const minMs = msArr[0];
    const maxMs = msArr[msArr.length - 1];
    const spanMs = Math.max(60000, maxMs - minMs);

    const maxVal = Math.max(
      maxShadowLimitMin + 5,
      ...sweepPoints.map((p) => Math.max(p.first_orbit_shadow_min || 0, p.longest_shadow_min || 0))
    );
    const yMax = Math.ceil(maxVal / 10) * 10;

    const xOf = (ms) => padL + ((ms - minMs) / spanMs) * plotW;
    const yOf = (v) => padT + (1 - Math.max(0, Math.min(yMax, v)) / yMax) * plotH;

    let svg = `<svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" style="display:block; background:#0b111e; border-radius:8px;">`;

    // Horizontal Y grid
    const ySteps = 4;
    for (let i = 0; i <= ySteps; i++) {
      const val = (yMax * i) / ySteps;
      const y = yOf(val);
      svg += `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="#1b263d" stroke-dasharray="2,3"/>`;
      svg += `<text x="${padL - 6}" y="${(y + 3).toFixed(1)}" fill="#64748b" font-size="10" font-family="JetBrains Mono, monospace" text-anchor="end">${val.toFixed(0)}m</text>`;
    }

    // Feasible window band
    const ws = parseMs(windowStartUtc);
    const we = parseMs(windowEndUtc);
    if (Number.isFinite(ws) && Number.isFinite(we)) {
      const x1 = Math.max(padL, xOf(ws));
      const x2 = Math.min(W - padR, xOf(we));
      if (x2 > x1) {
        svg += `<rect x="${x1.toFixed(1)}" y="${padT}" width="${(x2 - x1).toFixed(1)}" height="${plotH}" fill="rgba(16,185,129,0.12)" />`;
      }
    }

    // Hard limit line (45 min)
    const yLim = yOf(maxShadowLimitMin);
    svg += `<line x1="${padL}" y1="${yLim.toFixed(1)}" x2="${W - padR}" y2="${yLim.toFixed(1)}" stroke="#f43f5e" stroke-width="1.2" stroke-dasharray="4,3"/>`;
    svg += `<text x="${W - padR - 4}" y="${(yLim - 4).toFixed(1)}" fill="#fb7185" font-size="10" font-family="JetBrains Mono, monospace" text-anchor="end">${maxShadowLimitMin.toFixed(1)} min 硬限制</text>`;

    // Curves
    const ptsFirst = sweepPoints.map((p, i) => `${xOf(msArr[i]).toFixed(1)},${yOf(p.first_orbit_shadow_min).toFixed(1)}`).join(" ");
    const ptsLong = sweepPoints.map((p, i) => `${xOf(msArr[i]).toFixed(1)},${yOf(p.longest_shadow_min).toFixed(1)}`).join(" ");
    svg += `<polyline points="${ptsLong}" fill="none" stroke="#f59e0b" stroke-width="2"/>`;
    svg += `<polyline points="${ptsFirst}" fill="none" stroke="#38bdf8" stroke-width="2"/>`;

    // Current launch cursor
    const curMs = parseMs(currentLaunchUtc);
    if (Number.isFinite(curMs)) {
      const cx = Math.max(padL, Math.min(W - padR, xOf(curMs)));
      svg += `<line x1="${cx.toFixed(1)}" y1="${padT}" x2="${cx.toFixed(1)}" y2="${H - padB}" stroke="#f1f5f9" stroke-width="1.2" stroke-dasharray="3,2"/>`;
    }

    // X ticks (5 ticks)
    for (let i = 0; i < 5; i++) {
      const ms = minMs + (spanMs * i) / 4;
      const x = xOf(ms);
      const anchor = i === 0 ? "start" : i === 4 ? "end" : "middle";
      svg += `<text x="${x.toFixed(1)}" y="${H - 7}" fill="#94a3b8" font-size="10" font-family="JetBrains Mono, monospace" text-anchor="${anchor}">${fmtTs(ms, tzMode, false)}</text>`;
    }

    svg += `</svg>`;
    container.innerHTML = svg;
  }

  /* ------------------------------------------------------------------
   * 5. Per-Burn Sun Angle Evolution Curve (Module 3 Right Chart)
   * ------------------------------------------------------------------ */
  function renderSunAngleChart(container, opts) {
    if (!container) return;
    const {
      sweepPoints = [],
      windowStartUtc,
      windowEndUtc,
      currentLaunchUtc,
      sunAngleLimitDeg = 90.0,
      tzMode = "bjt",
    } = opts || {};

    if (!sweepPoints.length) {
      container.innerHTML = `<div class="empty-box">正在加载点火太阳角演化数据...</div>`;
      return;
    }

    const W = Math.max(420, container.clientWidth || 520);
    const H = 228;
    const padL = 44;
    const padR = 16;
    const padT = 18;
    const padB = 26;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const msArr = sweepPoints.map((p) => parseMs(p.launch_utc));
    const minMs = msArr[0];
    const maxMs = msArr[msArr.length - 1];
    const spanMs = Math.max(60000, maxMs - minMs);

    const burnKeys = Object.keys(sweepPoints[0].burn_theta_s || {});
    let minY = 40;
    let maxY = Math.max(105, sunAngleLimitDeg + 12);
    sweepPoints.forEach((p) => {
      burnKeys.forEach((k) => {
        const v = Number(p.burn_theta_s[k]);
        if (Number.isFinite(v)) {
          if (v < minY) minY = Math.floor(v / 10) * 10;
          if (v > maxY) maxY = Math.ceil((v + 5) / 10) * 10;
        }
      });
    });

    const xOf = (ms) => padL + ((ms - minMs) / spanMs) * plotW;
    const yOf = (v) => padT + (1 - (Math.max(minY, Math.min(maxY, v)) - minY) / Math.max(1, maxY - minY)) * plotH;

    let svg = `<svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" style="display:block; background:#0b111e; border-radius:8px;">`;

    for (let i = 0; i <= 4; i++) {
      const val = minY + ((maxY - minY) * i) / 4;
      const y = yOf(val);
      svg += `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="#1b263d" stroke-dasharray="2,3"/>`;
      svg += `<text x="${padL - 6}" y="${(y + 3).toFixed(1)}" fill="#64748b" font-size="10" font-family="JetBrains Mono, monospace" text-anchor="end">${val.toFixed(0)}°</text>`;
    }

    // Feasible window band
    const ws = parseMs(windowStartUtc);
    const we = parseMs(windowEndUtc);
    if (Number.isFinite(ws) && Number.isFinite(we)) {
      const x1 = Math.max(padL, xOf(ws));
      const x2 = Math.min(W - padR, xOf(we));
      if (x2 > x1) {
        svg += `<rect x="${x1.toFixed(1)}" y="${padT}" width="${(x2 - x1).toFixed(1)}" height="${plotH}" fill="rgba(16,185,129,0.12)" />`;
      }
    }

    // 90° threshold line
    const yLim = yOf(sunAngleLimitDeg);
    svg += `<line x1="${padL}" y1="${yLim.toFixed(1)}" x2="${W - padR}" y2="${yLim.toFixed(1)}" stroke="#f43f5e" stroke-width="1.3" stroke-dasharray="4,3"/>`;
    svg += `<text x="${W - padR - 4}" y="${(yLim - 4).toFixed(1)}" fill="#fb7185" font-size="10" font-family="JetBrains Mono, monospace" text-anchor="end">上限 ${sunAngleLimitDeg.toFixed(1)}°</text>`;

    const palette = ["#38bdf8", "#10b981", "#a78bfa", "#f59e0b", "#cbd5e1", "#fb7185"];
    burnKeys.forEach((bk, idx) => {
      const color = palette[idx % palette.length];
      const pts = sweepPoints
        .map((p, i) => `${xOf(msArr[i]).toFixed(1)},${yOf(Number(p.burn_theta_s[bk] || 0)).toFixed(1)}`)
        .join(" ");
      svg += `<polyline points="${pts}" fill="none" stroke="${color}" stroke-width="${idx === 0 ? 2.2 : 1.5}" stroke-opacity="${idx === 0 ? 1 : 0.82}"/>`;
      // Label at right end
      const lastV = Number(sweepPoints[sweepPoints.length - 1].burn_theta_s[bk] || 0);
      svg += `<text x="${(W - padR - 2).toFixed(1)}" y="${(yOf(lastV) - 3).toFixed(1)}" fill="${color}" font-size="9.5" font-family="JetBrains Mono, monospace" text-anchor="end">${escHtml(bk)}</text>`;
    });

    // Current launch cursor
    const curMs = parseMs(currentLaunchUtc);
    if (Number.isFinite(curMs)) {
      const cx = Math.max(padL, Math.min(W - padR, xOf(curMs)));
      svg += `<line x1="${cx.toFixed(1)}" y1="${padT}" x2="${cx.toFixed(1)}" y2="${H - padB}" stroke="#f1f5f9" stroke-width="1.2" stroke-dasharray="3,2"/>`;
    }

    for (let i = 0; i < 5; i++) {
      const ms = minMs + (spanMs * i) / 4;
      const x = xOf(ms);
      const anchor = i === 0 ? "start" : i === 4 ? "end" : "middle";
      svg += `<text x="${x.toFixed(1)}" y="${H - 7}" fill="#94a3b8" font-size="10" font-family="JetBrains Mono, monospace" text-anchor="${anchor}">${fmtTs(ms, tzMode, false)}</text>`;
    }

    svg += `</svg>`;
    container.innerHTML = svg;
  }

  /* ------------------------------------------------------------------
   * 6. Full-Mission Timeline Strip (Module 3 Bottom Card)
   * ------------------------------------------------------------------ */
  function renderMissionTimelineStrip(container, timeline) {
    if (!container || !timeline) return;
    const W = Math.max(720, container.clientWidth || 920);
    const H = 82;
    const padL = 78;
    const padR = 16;
    const plotW = W - padL - padR;
    const maxMin = Math.max(1000, Number(timeline.max_min) || 10500);
    const xOf = (m) => padL + (Math.max(0, Math.min(maxMin, m)) / maxMin) * plotW;

    let svg = `<svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" style="display:block; background:#0b111e; border-radius:8px;">`;
    // Top axis ticks
    [0, 0.25, 0.5, 0.75, 1.0].forEach((f, idx) => {
      const m = maxMin * f;
      const x = xOf(m);
      const anchor = idx === 0 ? "start" : idx === 4 ? "end" : "middle";
      const lbl = idx === 0 ? "T0 (0 min)" : idx === 4 ? `+${m.toFixed(0)}m (${(m / 1440).toFixed(1)}天)` : `+${m.toFixed(0)} min`;
      svg += `<line x1="${x.toFixed(1)}" y1="16" x2="${x.toFixed(1)}" y2="${H - 6}" stroke="#19253b" stroke-dasharray="2,3"/>`;
      svg += `<text x="${x.toFixed(1)}" y="12" fill="#64748b" font-size="9.5" font-family="JetBrains Mono, monospace" text-anchor="${anchor}">${lbl}</text>`;
    });

    // Lane 1: Burns & Shadows (y=24)
    svg += `<text x="10" y="36" fill="#94a3b8" font-size="10.5" font-family="Inter, sans-serif">点火 / 地影</text>`;
    svg += `<rect x="${padL}" y="26" width="${plotW}" height="14" rx="3" fill="#0e1525"/>`;
    (timeline.shadows || []).forEach((s) => {
      const x1 = xOf(s.start_min);
      const x2 = Math.max(x1 + 2, xOf(s.end_min));
      svg += `<rect x="${x1.toFixed(1)}" y="29" width="${(x2 - x1).toFixed(1)}" height="8" rx="2" fill="#64748b" fill-opacity="0.7"/>`;
    });
    (timeline.burns || []).forEach((b) => {
      const x1 = xOf(b.start_min);
      const w = Math.max(18, xOf(b.end_min) - x1);
      svg += `<rect x="${x1.toFixed(1)}" y="24" width="${w.toFixed(1)}" height="18" rx="3" fill="#f59e0b"/>`;
      svg += `<text x="${(x1 + w / 2).toFixed(1)}" y="36" fill="#0b111e" font-size="9.5" font-weight="700" font-family="JetBrains Mono, monospace" text-anchor="middle">${escHtml(b.label)}</text>`;
    });

    // Lane 2: Ground & Relay Coverage (y=52)
    svg += `<text x="10" y="64" fill="#94a3b8" font-size="10.5" font-family="Inter, sans-serif">测控覆盖</text>`;
    svg += `<rect x="${padL}" y="53" width="${plotW}" height="14" rx="3" fill="#0e1525"/>`;
    (timeline.relay_arcs || []).forEach((a) => {
      const x1 = xOf(a.start_min);
      const x2 = Math.max(x1 + 2, xOf(a.end_min));
      svg += `<rect x="${x1.toFixed(1)}" y="53" width="${(x2 - x1).toFixed(1)}" height="7" rx="2" fill="#38bdf8" fill-opacity="0.8"/>`;
    });
    (timeline.ground_arcs || []).forEach((a) => {
      const x1 = xOf(a.start_min);
      const x2 = Math.max(x1 + 2, xOf(a.end_min));
      svg += `<rect x="${x1.toFixed(1)}" y="60" width="${(x2 - x1).toFixed(1)}" height="7" rx="2" fill="#10b981" fill-opacity="0.85"/>`;
    });

    svg += `</svg>`;
    container.innerHTML = svg;
  }

  return {
    renderGanttChart,
    getLastGanttSvg,
    renderLongitudeStrip,
    renderGlobalTrackingMap,
    renderEclipseSensitivityChart,
    renderSunAngleChart,
    renderMissionTimelineStrip,
    fmtTs,
    fmtFullTs,
    cnStationName,
  };
})();
