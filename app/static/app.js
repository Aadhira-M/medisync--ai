const state = {
  snapshot: null,
  selectedPair: { facilityId: "FAC-A", medicineId: "MED-X" },
  isSimulating: false,
};

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => el.classList.add("hidden"), 3400);
}

function money(val) {
  return "$" + Number(val || 0).toLocaleString(undefined, { minimumFractionDigits: 0, maximumFractionDigits: 2 });
}

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

async function apiGet(url) {
  const res = await fetch(url);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "Request failed");
  return data;
}

async function apiPost(url, body = {}) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "Request failed");
  return data;
}

function renderAll(snap) {
  state.snapshot = snap;
  document.getElementById("sim-banner").classList.toggle("hidden", !state.isSimulating);

  // KPIs
  const k = snap.kpis;
  document.getElementById("kpi-stockouts").textContent = `${k.critical_stockouts} Critical / ${k.high_risk_stockouts} High`;
  document.getElementById("kpi-stockouts-sub").textContent = `${k.at_risk_total} facility-medicine pairs at risk`;
  document.getElementById("kpi-expiry").textContent = money(k.expiry_wastage_value);
  document.getElementById("kpi-expiry-sub").textContent = `${k.expiry_wastage_units} units projected to expire unused`;
  document.getElementById("kpi-transfers").textContent = String(k.active_transfer_proposals);
  document.getElementById("kpi-transfers-sub").textContent = `${money(k.potential_savings_value)} expiry waste preventable`;
  document.getElementById("kpi-procurement").textContent = money(k.recommended_procurement_value);
  document.getElementById("kpi-procurement-sub").textContent = `${snap.procurement.filter(p => p.status !== "DISMISSED").length} POs tracked`;
  document.getElementById("kpi-resilience").textContent = `${k.network_resilience_score}%`;

  document.getElementById("pill-transfers").textContent = String(
    snap.transfers.filter((t) => ["PENDING_APPROVAL", "APPROVED", "IN_TRANSIT", "SIMULATED"].includes(t.status)).length
  );
  document.getElementById("pill-expiry").textContent = String(
    snap.expiry_alerts.filter((a) => a.projected_wasted_units > 0).length
  );
  document.getElementById("pill-procurement").textContent = String(
    snap.procurement.filter((p) => ["RECOMMENDED", "APPROVED"].includes(p.status)).length
  );

  renderMatrix(snap);
  renderDepletionChart(snap);
  renderInsights(snap);
  renderTransfers(snap);
  renderExpiry(snap);
  renderProcurement(snap);
  populateSelectors(snap);
}

function renderMatrix(snap) {
  const head = document.getElementById("matrix-head");
  const body = document.getElementById("matrix-body");
  head.innerHTML =
    `<th>Medicine</th>` +
    snap.facilities
      .map((f) => `<th>${escapeHtml(f.short_code)}<br><span class="muted" style="font-weight:400;text-transform:none">${escapeHtml(f.city)}</span></th>`)
      .join("");

  body.innerHTML = snap.matrix
    .map((row) => {
      const coldTag = row.cold_chain_required ? `<span class="badge badge-SURPLUS" title="Requires Cold-Chain">Cold-Chain</span>` : "";
      const cellsHtml = snap.facilities
        .map((fac) => {
          const c = row.cells[fac.id];
          const isSelected = state.selectedPair.facilityId === fac.id && state.selectedPair.medicineId === row.medicine_id;
          return `
            <td>
              <div class="matrix-cell ${isSelected ? "selected" : ""}" data-fac="${fac.id}" data-med="${row.medicine_id}">
                <div class="cell-top">
                  <span>${c.stock} ${escapeHtml(row.unit)}</span>
                  <span class="badge badge-${c.risk_level}">${c.risk_level}</span>
                </div>
                <div class="cell-sub">${c.days_to_stockout >= 365 ? "365+ d" : c.days_to_stockout + "d"} cover · ${c.daily_demand}/d</div>
              </div>
            </td>
          `;
        })
        .join("");
      return `
        <tr>
          <td>
            <strong>${escapeHtml(row.medicine_name)}</strong><br>
            <span class="muted" style="font-size:0.76rem">${escapeHtml(row.criticality)}</span> ${coldTag}
          </td>
          ${cellsHtml}
        </tr>
      `;
    })
    .join("");

  body.querySelectorAll(".matrix-cell").forEach((el) => {
    el.addEventListener("click", () => {
      state.selectedPair = { facilityId: el.dataset.fac, medicineId: el.dataset.med };
      renderMatrix(state.snapshot);
      renderDepletionChart(state.snapshot);
    });
  });
}

function renderDepletionChart(snap) {
  const box = document.getElementById("depletion-chart");
  const fc = snap.forecasts.find(
    (f) => f.facility_id === state.selectedPair.facilityId && f.medicine_id === state.selectedPair.medicineId
  ) || snap.forecasts[0];

  if (!fc) {
    box.innerHTML = `<p class="muted">No forecast data available.</p>`;
    return;
  }

  document.getElementById("chart-subtitle").textContent = `${fc.facility_name} · ${fc.medicine_name}`;
  document.getElementById("chart-meta").innerHTML =
    `Runway: <strong>${fc.days_to_stockout} days</strong><br>ML Demand: <strong>${fc.predicted_daily_demand} ${escapeHtml(fc.unit)}/day</strong> (conf ${(fc.confidence * 100).toFixed(0)}%)`;

  const pts = fc.depletion_curve;
  const w = 540, h = 240, padL = 44, padR = 16, padT = 20, padB = 34;
  const maxY = Math.max(10, fc.current_stock * 1.15, fc.predicted_daily_demand * fc.safety_days * 1.3);
  const maxX = Math.max(1, pts.length - 1);

  const xPos = (d) => padL + (d / maxX) * (w - padL - padR);
  const yPos = (val) => h - padB - (val / maxY) * (h - padT - padB);

  const pathD = pts
    .map((p, i) => `${i === 0 ? "M" : "L"}${xPos(p.day).toFixed(1)},${yPos(p.projected_stock).toFixed(1)}`)
    .join(" ");
  const areaD = `${pathD} L${xPos(pts[pts.length - 1].day).toFixed(1)},${yPos(0).toFixed(1)} L${xPos(0).toFixed(1)},${yPos(0).toFixed(1)} Z`;

  const safetyUnits = fc.predicted_daily_demand * fc.safety_days;
  const safetyY = yPos(Math.min(maxY, safetyUnits));
  const strokeColor = fc.risk_level === "CRITICAL" ? "#dc2626" : fc.risk_level === "HIGH" ? "#ea580c" : "#0284c7";

  const zeroDay = fc.days_to_stockout <= 30 ? fc.days_to_stockout : null;
  const zeroMarker = zeroDay !== null
    ? `<circle cx="${xPos(zeroDay).toFixed(1)}" cy="${yPos(0).toFixed(1)}" r="5" fill="#dc2626" />
       <text x="${Math.min(w - 80, xPos(zeroDay) + 6).toFixed(1)}" y="${(yPos(0) - 8).toFixed(1)}" font-size="11" font-weight="700" fill="#dc2626">Stockout Day ${zeroDay}</text>`
    : "";

  box.innerHTML = `
    <svg viewBox="0 0 ${w} ${h}" width="100%" height="250" role="img" aria-label="30-day stock depletion chart">
      <defs>
        <linearGradient id="areaGrad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="${strokeColor}" stop-opacity="0.25" />
          <stop offset="100%" stop-color="${strokeColor}" stop-opacity="0.02" />
        </linearGradient>
      </defs>
      <line x1="${padL}" y1="${padT}" x2="${padL}" y2="${h - padB}" stroke="#cbd5e1" />
      <line x1="${padL}" y1="${h - padB}" x2="${w - padR}" y2="${h - padB}" stroke="#cbd5e1" />
      <line x1="${padL}" y1="${safetyY.toFixed(1)}" x2="${w - padR}" y2="${safetyY.toFixed(1)}" stroke="#f59e0b" stroke-dasharray="5 4" />
      <text x="${padL + 6}" y="${Math.max(14, safetyY - 5).toFixed(1)}" font-size="10" fill="#b45309">Safety Buffer (${safetyUnits.toFixed(0)} ${escapeHtml(fc.unit)})</text>
      <path d="${areaD}" fill="url(#areaGrad)" />
      <path d="${pathD}" fill="none" stroke="${strokeColor}" stroke-width="2.8" />
      ${zeroMarker}
      <text x="${padL}" y="${h - 10}" font-size="11" fill="#64748b">Today</text>
      <text x="${(w / 2).toFixed(0)}" y="${h - 10}" font-size="11" fill="#64748b">Day 15</text>
      <text x="${w - 50}" y="${h - 10}" font-size="11" fill="#64748b">Day 30</text>
      <text x="6" y="${padT + 8}" font-size="10" fill="#64748b">${Math.round(maxY)}</text>
      <text x="14" y="${h - padB}" font-size="10" fill="#64748b">0</text>
    </svg>
  `;
}

function renderInsights(snap) {
  const el = document.getElementById("insights-list");
  if (!snap.insights.length) {
    el.innerHTML = `<p class="muted">No active supply-chain risks detected across facilities.</p>`;
    return;
  }
  el.innerHTML = snap.insights
    .map((ins) => `
      <div class="item-card">
        <div class="item-top">
          <span class="item-title">${escapeHtml(ins.facility_short)} — ${escapeHtml(ins.medicine_name)}</span>
          <span class="badge badge-${ins.severity}">${ins.severity}</span>
        </div>
        <div class="item-rationale"><strong>Why:</strong> ${escapeHtml(ins.why_happening)}</div>
        <div class="item-rationale"><strong>Affected:</strong> ${escapeHtml(ins.affected_facilities.join(", "))}</div>
        <div class="item-rationale"><strong>Action:</strong> ${escapeHtml(ins.recommended_action)}</div>
        <div class="item-rationale" style="margin-bottom:0;color:#065f46"><strong>Expected Impact:</strong> ${escapeHtml(ins.expected_impact)}</div>
      </div>
    `)
    .join("");
}

function renderTransfers(snap) {
  const list = document.getElementById("transfers-list");
  if (!snap.transfers.length) {
    list.innerHTML = `<p class="muted">No inter-facility transfers required under current stock levels.</p>`;
  } else {
    list.innerHTML = snap.transfers
      .map((t) => {
        let btns = "";
        if (!state.isSimulating) {
          if (t.status === "PENDING_APPROVAL") {
            btns = `
              <button class="btn btn-success btn-sm" onclick="transferAction('${t.id}','approve')">Approve Proposal</button>
              <button class="btn btn-danger btn-sm" onclick="transferAction('${t.id}','reject')">Reject</button>
            `;
          } else if (t.status === "APPROVED") {
            btns = `
              <button class="btn btn-primary btn-sm" onclick="transferAction('${t.id}','dispatch')">Dispatch Courier</button>
              <button class="btn btn-success btn-sm" onclick="transferAction('${t.id}','complete')">Complete &amp; Receive Stock</button>
            `;
          } else if (t.status === "IN_TRANSIT") {
            btns = `<button class="btn btn-success btn-sm" onclick="transferAction('${t.id}','complete')">Mark Delivered &amp; Update Stock</button>`;
          }
        }
        return `
          <div class="item-card">
            <div class="item-top">
              <span class="item-title">${escapeHtml(t.id)} · ${escapeHtml(t.from_short)} → ${escapeHtml(t.to_short)} · ${escapeHtml(t.medicine_name)}</span>
              <div>
                <span class="badge badge-${t.status}">${t.status.replaceAll("_", " ")}</span>
                <span class="badge badge-SURPLUS">Score ${t.priority_score}</span>
              </div>
            </div>
            <div class="item-grid">
              <div><strong>Quantity:</strong> ${t.quantity} ${escapeHtml(t.unit)}</div>
              <div><strong>Batch:</strong> ${escapeHtml(t.batch_code)} (exp ${escapeHtml(t.expiry_date)})</div>
              <div><strong>Transit:</strong> ${t.distance_km} km · ${t.transit_hours}h (${money(t.estimated_cost)})</div>
              <div><strong>Expiry Waste Saved:</strong> ${t.wastage_prevented_units} ${escapeHtml(t.unit)}</div>
            </div>
            <p class="item-rationale">${escapeHtml(t.rationale)}</p>
            <div class="item-actions">${btns}</div>
          </div>
        `;
      })
      .join("");
  }

  const blocked = document.getElementById("blocked-list");
  if (!snap.blocked_routes.length) {
    blocked.innerHTML = `<p class="muted">No route or cold-chain violations detected.</p>`;
  } else {
    blocked.innerHTML = snap.blocked_routes
      .map((b) => `
        <div class="item-card">
          <div class="item-top">
            <span class="item-title">${escapeHtml(b.from_facility_id)} → ${escapeHtml(b.to_facility_id)} · ${escapeHtml(b.medicine_name)}</span>
            <span class="badge badge-HIGH">BLOCKED</span>
          </div>
          <p class="item-rationale" style="margin-bottom:0">${escapeHtml(b.reason)}</p>
        </div>
      `)
      .join("");
  }
}

function renderExpiry(snap) {
  const tbody = document.getElementById("expiry-body");
  if (!snap.expiry_alerts.length) {
    tbody.innerHTML = `<tr><td colspan="10" class="muted">All inventory batches have healthy shelf life.</td></tr>`;
    return;
  }
  tbody.innerHTML = snap.expiry_alerts
    .map((a) => `
      <tr>
        <td><strong>${escapeHtml(a.facility_short)}</strong></td>
        <td>${escapeHtml(a.medicine_name)}</td>
        <td><code>${escapeHtml(a.batch_code)}</code></td>
        <td>${a.batch_quantity} ${escapeHtml(a.unit)}</td>
        <td>${a.days_until_expiry}d (${escapeHtml(a.expiry_date)})</td>
        <td>${a.predicted_daily_demand}/d</td>
        <td><strong>${a.projected_wasted_units} ${escapeHtml(a.unit)}</strong></td>
        <td>${money(a.wastage_value)}</td>
        <td><span class="badge badge-${a.urgency}">${a.urgency}</span></td>
        <td style="font-size:0.8rem">${escapeHtml(a.recommendation)}</td>
      </tr>
    `)
    .join("");
}

function renderProcurement(snap) {
  const tbody = document.getElementById("procurement-body");
  if (!snap.procurement.length) {
    tbody.innerHTML = `<tr><td colspan="10" class="muted">No purchase orders needed at this time.</td></tr>`;
    return;
  }
  tbody.innerHTML = snap.procurement
    .map((p) => {
      let actions = "";
      if (p.status === "RECOMMENDED") {
        actions = `
          <button class="btn btn-primary btn-sm" onclick="procurementAction('${p.id}','approve')">Approve PO</button>
          <button class="btn btn-success btn-sm" onclick="procurementAction('${p.id}','receive')">Receive Stock</button>
        `;
      } else if (p.status === "APPROVED") {
        actions = `<button class="btn btn-success btn-sm" onclick="procurementAction('${p.id}','receive')">Receive Stock</button>`;
      }
      return `
        <tr>
          <td><code>${escapeHtml(p.id)}</code></td>
          <td><strong>${escapeHtml(p.facility_short)}</strong></td>
          <td>${escapeHtml(p.medicine_name)}</td>
          <td><strong>${p.recommended_qty} ${escapeHtml(p.unit)}</strong></td>
          <td>${money(p.estimated_cost)}</td>
          <td>${p.lead_time_days}d</td>
          <td><span class="badge badge-${p.urgency}">${p.urgency}</span></td>
          <td><span class="badge badge-${p.status}">${p.status}</span></td>
          <td style="font-size:0.79rem;max-width:300px">${escapeHtml(p.rationale)}</td>
          <td><div class="item-actions">${actions}</div></td>
        </tr>
      `;
    })
    .join("");
}

function populateSelectors(snap) {
  const facOptions = snap.facilities.map((f) => `<option value="${f.id}">${escapeHtml(f.name)}</option>`).join("");
  const medOptions = snap.medicines.map((m) => `<option value="${m.id}">${escapeHtml(m.name)}</option>`).join("");

  ["sim-facility", "batch-facility"].forEach((id) => {
    const sel = document.getElementById(id);
    const prev = sel.value;
    sel.innerHTML = facOptions;
    if (prev) sel.value = prev;
  });
  ["sim-medicine", "batch-medicine"].forEach((id) => {
    const sel = document.getElementById(id);
    const prev = sel.value;
    sel.innerHTML = medOptions;
    if (prev) sel.value = prev;
  });
  const expInput = document.getElementById("batch-exp");
  if (!expInput.value) {
    const d = new Date(Date.now() + 90 * 86400000);
    expInput.value = d.toISOString().slice(0, 10);
  }
}

window.transferAction = async (id, action) => {
  try {
    const res = await apiPost(`/api/transfers/${encodeURIComponent(id)}/action`, {
      action,
      reviewer: "Chief Pharmacist",
    });
    renderAll(res.snapshot);
    showToast(`Transfer ${id}: ${action.toUpperCase()} completed.`);
  } catch (err) {
    showToast("Error: " + err.message);
  }
};

window.procurementAction = async (id, action) => {
  try {
    const res = await apiPost(`/api/procurement/${encodeURIComponent(id)}/action`, {
      action,
      reviewer: "Supply Chain Manager",
    });
    renderAll(res.snapshot);
    showToast(`Order ${id}: ${action.toUpperCase()} completed.`);
  } catch (err) {
    showToast("Error: " + err.message);
  }
};

async function loadDashboard() {
  try {
    state.isSimulating = false;
    const snap = await apiGet("/api/dashboard");
    renderAll(snap);
  } catch (err) {
    showToast("Failed to load dashboard: " + err.message);
  }
}

function setupEvents() {
  // Tabs
  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById("tab-" + btn.dataset.tab).classList.add("active");
    });
  });

  document.getElementById("btn-refresh").addEventListener("click", loadDashboard);

  document.getElementById("btn-reset-demo").addEventListener("click", async () => {
    try {
      state.isSimulating = false;
      const snap = await apiPost("/api/reset-demo");
      renderAll(snap);
      showToast("Reset to Realistic 3-Facility Healthcare Scenario.");
    } catch (err) {
      showToast("Reset failed: " + err.message);
    }
  });

  // Copilot
  document.querySelectorAll(".chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      document.getElementById("copilot-input").value = chip.dataset.q;
      document.getElementById("copilot-form").dispatchEvent(new Event("submit"));
    });
  });

  document.getElementById("copilot-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = document.getElementById("copilot-input");
    const q = input.value.trim();
    if (!q) return;
    const out = document.getElementById("copilot-output");
    out.innerHTML = `<p class="muted">Analyzing live telemetry...</p>`;
    try {
      const res = await apiPost("/api/copilot", { question: q });
      const formatted = escapeHtml(res.answer)
        .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
        .replace(/`(.+?)`/g, "<code>$1</code>")
        .replace(/\n/g, "<br>");
      out.innerHTML = `<div style="font-size:0.74rem;color:#64748b;margin-bottom:6px">Engine: ${escapeHtml(res.engine)}</div><div>${formatted}</div>`;
    } catch (err) {
      out.innerHTML = `<p style="color:#dc2626">${escapeHtml(err.message)}</p>`;
    }
  });

  // Simulator
  const multSlider = document.getElementById("sim-mult");
  multSlider.addEventListener("input", () => {
    document.getElementById("sim-mult-val").textContent = `${multSlider.value}x`;
  });

  document.getElementById("sim-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const stockRaw = document.getElementById("sim-stock").value.trim();
    try {
      state.isSimulating = true;
      const snap = await apiPost("/api/simulate", {
        facility_id: document.getElementById("sim-facility").value,
        medicine_id: document.getElementById("sim-medicine").value,
        demand_multiplier: parseFloat(multSlider.value),
        stock_override: stockRaw === "" ? null : parseFloat(stockRaw),
      });
      state.selectedPair = {
        facilityId: document.getElementById("sim-facility").value,
        medicineId: document.getElementById("sim-medicine").value,
      };
      renderAll(snap);
      showToast("What-If simulation applied (non-destructive).");
    } catch (err) {
      showToast("Simulation error: " + err.message);
    }
  });

  document.getElementById("btn-clear-sim").addEventListener("click", loadDashboard);

  // Batch update
  document.getElementById("batch-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      state.isSimulating = false;
      const snap = await apiPost("/api/inventory/batch", {
        facility_id: document.getElementById("batch-facility").value,
        medicine_id: document.getElementById("batch-medicine").value,
        batch_code: document.getElementById("batch-code").value.trim(),
        quantity: parseFloat(document.getElementById("batch-qty").value),
        expiry_date: document.getElementById("batch-exp").value,
      });
      renderAll(snap);
      showToast("Batch saved and intelligence recomputed.");
    } catch (err) {
      showToast("Batch error: " + err.message);
    }
  });

  // CSV Import
  document.getElementById("csv-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const raw = document.getElementById("csv-input").value.trim();
    if (!raw) return;
    const csvWithHeader = raw.startsWith("facility_id")
      ? raw
      : "facility_id,medicine_id,batch_code,quantity,expiry_date\n" + raw;
    try {
      state.isSimulating = false;
      const snap = await apiPost("/api/inventory/import-csv", { csv: csvWithHeader });
      renderAll(snap);
      showToast(`Imported ${snap.imported_count || 1} CSV batch record(s).`);
    } catch (err) {
      showToast("CSV Import error: " + err.message);
    }
  });
}

setupEvents();
loadDashboard();
