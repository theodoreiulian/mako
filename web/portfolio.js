// Remora Portfolio Manager (Kraken Pro Spot & Derivatives + Health + Crash Dips Actions).
import { icon } from "/static/icons.js";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const PF_STAGE_LABELS = {
  sync: "Kraken Pro sync",
  macro: "Macro & F&G",
  analyze_spot: "Spot analysis",
  analyze_derivs: "Derivs analysis",
  health: "Health & swaps",
  ai: "AI strategist",
};

const pstate = {
  inited: false,
  status: null,
  data: null,
  syncing: false,
  analyzing: false,
  stages: {},
  viewMode: "all", // "all" | "spot" | "derivatives"
  showKeysPanel: false,
  keyMsg: null,
  keyErr: null,
  spotFilter: { kind: "all", hideDust: true, q: "" },
  spotSort: { key: "value", asc: false },
  spotOpen: new Set(),
  derivFilter: { kind: "all", q: "" },
  derivSort: { key: "notional", asc: false },
  derivOpen: new Set(),
  orderLog: [],
  showOrdersLog: false,
  _auditSwaps: [],
  _auditIdle: [],
  callbacks: {
    onPortfolioUpdated: null,
    onInspectInCrash: null,
    onRunCrashScan: null,
    onSettingsSynced: null,
    onOpenTradeModal: null,
    onQuickExecute: null,
  },
};

// ---------- formatting ----------
function fmtPx(x) {
  if (x == null || isNaN(x)) return "–";
  const a = Math.abs(x);
  const d = a >= 1000 ? 1 : a >= 100 ? 2 : a >= 1 ? 3 : a >= 0.01 ? 5 : 8;
  return "$" + Number(x).toLocaleString("en-US", { minimumFractionDigits: Math.min(d, 2), maximumFractionDigits: d });
}
const fmtNum = (x, d = 1) => (x == null || isNaN(x) ? "–" : Number(x).toFixed(d));
const fmtQty = (x) => {
  if (x == null || isNaN(x)) return "–";
  const a = Math.abs(x);
  const d = a >= 1000 ? 1 : a >= 10 ? 2 : a >= 1 ? 4 : 6;
  return Number(x).toLocaleString("en-US", { maximumFractionDigits: d });
};
const fmtPct = (x, d = 1, sign = false) =>
  x == null || isNaN(x) ? "–" : `${sign && x > 0 ? "+" : ""}${Number(x).toFixed(d)}%`;
const fmtEur = (x, d = 2) =>
  x == null || isNaN(x) ? "–" : `${x < 0 ? "−" : ""}${Math.abs(x).toFixed(d)} €`;
const fmtSignedEur = (x, d = 2) =>
  x == null || isNaN(x) ? "–" : `${x > 0 ? "+" : x < 0 ? "−" : ""}${Math.abs(x).toFixed(d)} €`;
const cls = (x) => (x > 0 ? "up" : x < 0 ? "down" : "");
function ago(ts) {
  if (!ts) return "never";
  const m = Math.max(0, Math.round((Date.now() / 1000 - ts) / 60));
  if (m < 1) return "just now";
  if (m < 60) return `${m}m ago`;
  const h = Math.round(m / 60);
  if (h < 48) return `${h}h ago`;
  return `${Math.round(h / 24)}d ago`;
}
function niceStep(raw) {
  const p = Math.pow(10, Math.floor(Math.log10(Math.max(raw, 1e-8))));
  const f = raw / p;
  return (f < 1.5 ? 1 : f < 3 ? 2 : f < 7 ? 5 : 10) * p;
}

async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
}

function notifyUpdated() {
  if (pstate.callbacks.onPortfolioUpdated) {
    pstate.callbacks.onPortfolioUpdated(pstate.data);
  }
}

// ---------- SSE for Deep Analysis ----------
function connectPortfolioSSE() {
  const es = new EventSource("/api/portfolio/events");
  es.onmessage = async (m) => {
    const ev = JSON.parse(m.data);
    if (ev.type === "stage") {
      pstate.stages[ev.stage] = { ...(pstate.stages[ev.stage] || {}), ...ev };
      $("#portfolioRail").hidden = false;
      setAnalyzing(true);
      renderPortfolioRail();
    } else if (ev.type === "progress") {
      pstate.stages[ev.stage] = {
        ...(pstate.stages[ev.stage] || {}),
        done: ev.done,
        total: ev.total,
        status: "running",
      };
      renderPortfolioRail();
      if (ev.msg) portfolioRailLog(ev.msg);
    } else if (ev.type === "log") {
      portfolioRailLog(ev.msg, ev.level);
    } else if (ev.type === "done") {
      portfolioRailLog(`Portfolio analysis completed in ${ev.elapsed}s`);
      setAnalyzing(false);
      await loadPortfolio();
      await loadPortfolioStatus();
      setTimeout(() => {
        if (!pstate.analyzing) $("#portfolioRail").hidden = true;
      }, 4500);
    } else if (ev.type === "error") {
      portfolioRailLog(ev.msg, "warn");
      setAnalyzing(false);
    }
  };
}

function portfolioRailLog(msg, level) {
  const el = $("#portfolioRailLog");
  if (el) el.innerHTML = `<span class="${level === "warn" ? "warn" : ""}">${esc(msg)}</span>`;
}

function renderPortfolioRail() {
  const el = $("#portfolioStages");
  if (!el) return;
  const order = pstate.status?.stage_order || Object.keys(PF_STAGE_LABELS);
  el.className = "stages stages-6";
  el.innerHTML = order
    .map((k) => {
      const s = pstate.stages[k] || { status: "pending", done: 0, total: 0 };
      const pct = s.status === "done" ? 100 : s.total ? Math.min(100, (s.done / s.total) * 100) : 0;
      const right = s.status === "skipped" ? "skipped" : s.total ? `${s.done}/${s.total}` : "";
      return `<li class="stage ${s.status}"><div class="t"><span>${PF_STAGE_LABELS[k] || k}</span><span>${right}</span></div><div class="track"><i style="width:${pct}%"></i></div></li>`;
    })
    .join("");
}

function setAnalyzing(on) {
  pstate.analyzing = on;
  const b = $("#pfAnalyzeBtn");
  if (b) {
    b.classList.toggle("running", on);
    const lbl = $(".scan-label", b);
    if (lbl) lbl.textContent = on ? "Cancel" : "Analyze";
  }
}

// ---------- Data Loading & Actions ----------
async function loadPortfolioStatus() {
  try {
    pstate.status = await api("/api/portfolio/status");
    const st = pstate.status.settings || {};
    if (st.portfolio_view_mode) pstate.viewMode = st.portfolio_view_mode;
    if (st.portfolio_hide_dust != null) pstate.spotFilter.hideDust = Boolean(st.portfolio_hide_dust);
    setAnalyzing(pstate.status.running);
    if (pstate.status.running && pstate.status.stages) {
      pstate.stages = pstate.status.stages;
      $("#portfolioRail").hidden = false;
      renderPortfolioRail();
    }
  } catch {
    // ignore
  }
}

async function refreshOrderLog() {
  try {
    const res = await api("/api/trade/orders?limit=30");
    pstate.orderLog = res.orders || [];
  } catch {
    // ignore
  }
}

async function loadPortfolio() {
  try {
    pstate.data = await api("/api/portfolio");
    await refreshOrderLog();
    renderPortfolio();
    notifyUpdated();
  } catch {
    renderPortfolio();
  }
}

async function syncPortfolioNow() {
  if (pstate.syncing) return;
  pstate.syncing = true;
  renderPortfolio();
  try {
    pstate.data = await api("/api/portfolio/sync", { method: "POST" });
    await refreshOrderLog();
  } catch (err) {
    pstate.keyErr = err.message;
  } finally {
    pstate.syncing = false;
    renderPortfolio();
    notifyUpdated();
  }
}

async function startPortfolioAnalysis() {
  if (pstate.analyzing) {
    await api("/api/portfolio/analyze/cancel", { method: "POST" }).catch(() => {});
    setAnalyzing(false);
    return;
  }
  pstate.stages = {};
  $("#portfolioRail").hidden = false;
  renderPortfolioRail();
  portfolioRailLog("Syncing Kraken Pro and scoring positions…");
  try {
    await api("/api/portfolio/analyze", { method: "POST" });
    setAnalyzing(true);
  } catch (err) {
    portfolioRailLog(err.message, "warn");
  }
}

async function syncCapitalToSettings() {
  try {
    const res = await api("/api/portfolio/sync-capital", { method: "POST" });
    if (res.settings && pstate.callbacks.onSettingsSynced) {
      pstate.callbacks.onSettingsSynced(res.settings);
    }
    pstate.keyMsg = `Synced settings (${Object.entries(res.updated || {}).map(([k, v]) => `${k}=${v}€`).join(", ") || "unchanged"}).`;
    pstate.keyErr = null;
    renderPortfolio();
  } catch (err) {
    pstate.keyErr = err.message;
    renderPortfolio();
  }
}

// ---------- Credentials Panel ----------
export function renderKrakenKeysControls(containerEl, { compact = false, onChanged = null } = {}) {
  if (!containerEl) return;
  const creds = pstate.data?.credentials || pstate.status?.credentials || {};
  const spotTag = creds.spot_configured
    ? `<span class="up">Connected (${esc(creds.spot_key_hint)})</span>`
    : `<span class="muted">Not linked</span>`;
  const futTag = creds.futures_configured
    ? `<span class="up">Connected (${esc(creds.futures_key_hint)})</span>`
    : `<span class="muted">Not linked</span>`;

  containerEl.innerHTML = `
    <div class="pf-keys-box ${compact ? "compact" : ""}">
      <div class="pf-keys-perms">
        <span><b>Sync only:</b> Spot <code>Query Funds / Orders / Ledgers</code> · Futures <code>General API = Read Only</code> (no withdrawals ever).</span>
        <span><b>1-click SL/TP &amp; trades:</b> add Spot <code>Create/Cancel Orders</code> or Futures <code>Full Access</code>, or test in Dry-Run mode via Settings.</span>
      </div>
      <form id="pfKeysForm_${compact ? "side" : "main"}" class="pf-connect-grid">
        <div class="wb-card">
          <div class="tk-head">
            <h4>Kraken Spot</h4>
            <small>${spotTag}</small>
          </div>
          <label class="pf-in"><span>API Key</span><input type="text" name="spot_key" placeholder="${creds.spot_configured ? esc(creds.spot_key_hint) + " (keep)" : "Paste Spot API Key"}" autocomplete="off" /></label>
          <label class="pf-in"><span>Private Secret</span><input type="password" name="spot_secret" placeholder="${creds.spot_configured ? "•••••••• (keep)" : "Paste Base64 Secret"}" autocomplete="off" /></label>
          ${creds.spot_configured && creds.spot_source === "local" ? `<button type="button" class="mini-btn" data-disconnect="spot">Disconnect</button>` : ""}
        </div>
        <div class="wb-card">
          <div class="tk-head">
            <h4>Kraken Futures</h4>
            <small>${futTag}</small>
          </div>
          <label class="pf-in"><span>API Key</span><input type="text" name="futures_key" placeholder="${creds.futures_configured ? esc(creds.futures_key_hint) + " (keep)" : "Paste Futures API Key"}" autocomplete="off" /></label>
          <label class="pf-in"><span>Private Secret</span><input type="password" name="futures_secret" placeholder="${creds.futures_configured ? "•••••••• (keep)" : "Paste Base64 Secret"}" autocomplete="off" /></label>
          ${creds.futures_configured && creds.futures_source === "local" ? `<button type="button" class="mini-btn" data-disconnect="futures">Disconnect</button>` : ""}
        </div>
        <div class="pf-keys-actions">
          <button type="submit" class="scan">Save &amp; Connect</button>
          <span class="mini muted">Saved locally in <code>data/kraken_keys.json</code>.</span>
          <span class="pf-keys-msg" id="pfKeysStatusMsg"></span>
        </div>
      </form>
    </div>
  `;

  const form = $("form", containerEl);
  const msgEl = $("#pfKeysStatusMsg", containerEl);
  if (pstate.keyErr && msgEl) msgEl.innerHTML = `<span class="down">${esc(pstate.keyErr)}</span>`;
  else if (pstate.keyMsg && msgEl) msgEl.innerHTML = `<span class="up">${esc(pstate.keyMsg)}</span>`;

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(form);
    const body = {};
    for (const k of ["spot_key", "spot_secret", "futures_key", "futures_secret"]) {
      const v = String(fd.get(k) || "").trim();
      if (v) body[k] = v;
    }
    if (!Object.keys(body).length) {
      msgEl.innerHTML = `<span class="warn-t">Enter an API key and secret pair.</span>`;
      return;
    }
    msgEl.innerHTML = `<span class="muted">Testing connection…</span>`;
    try {
      const res = await api("/api/portfolio/credentials", { method: "POST", body: JSON.stringify(body) });
      pstate.keyErr = null;
      pstate.keyMsg = "Connected.";
      pstate.showKeysPanel = false;
      await loadPortfolioStatus();
      await syncPortfolioNow();
      if (onChanged) onChanged(res);
    } catch (err) {
      pstate.keyErr = err.message;
      msgEl.innerHTML = `<span class="down">${esc(err.message)}</span>`;
    }
  });

  $$("[data-disconnect]", containerEl).forEach((btn) =>
    btn.addEventListener("click", async () => {
      const venue = btn.dataset.disconnect;
      await api(`/api/portfolio/credentials/${encodeURIComponent(venue)}`, { method: "DELETE" });
      pstate.keyMsg = `Disconnected ${venue}.`;
      pstate.keyErr = null;
      await loadPortfolioStatus();
      await syncPortfolioNow();
      if (onChanged) onChanged();
    })
  );
}

// ---------- UI Badges & Shared Helpers ----------
function healthBadgeHtml(h) {
  if (!h) return `<span class="health-badge watch">–</span>`;
  const st = h.health_status || "watch";
  const lbl = { healthy: "Healthy", watch: "Watch", at_risk: "At Risk", critical: "Critical" }[st] || st;
  return `<span class="health-badge ${esc(st)}">${Math.round(h.health_score ?? 0)} · ${lbl}</span>`;
}

function actionPillHtml(h) {
  if (!h) return "";
  const act = h.action || "hold";
  const compact = {
    hold: "Hold",
    reserve: "Reserve",
    hold_add: "Hold + Add",
    trim: "Trim",
    reduce: "Reduce",
    tighten_tp: "Lock Profit",
    deploy_excess: "Deploy Cash",
    set_stop: "Set Stop",
    rotate: "Rotate",
    close_rotate: "Close / Rotate",
    close: "Close",
  }[act];
  return `<span class="action-pill ${esc(act)}">${esc(compact || h.action_label || act)}</span>`;
}

function renderSubScoreBars(subScores, labels) {
  if (!subScores) return "";
  return `<div class="pillars">${labels
    .map(([k, lbl, w]) => {
      const v = Number(subScores[k] ?? 50);
      const barCls = v >= 70 ? "up-bar" : v >= 48 ? "mid-bar" : "dn-bar";
      return `<div class="p-row"><span class="p-lbl">${lbl} <small>${w}</small></span><span class="p-track"><i class="${barCls}" style="width:${Math.min(100, v)}%"></i></span><span class="p-val">${v.toFixed(0)}</span></div>`;
    })
    .join("")}</div>`;
}

function renderReplacementsHtml(reps, currentName, fromPos = null, venue = "spot", openByDefault = false) {
  if (!reps || !reps.length) return "";
  const fromSym = fromPos ? (venue === "derivatives" ? fromPos.symbol : fromPos.asset) : "";
  const listHtml = `<div class="swap-list">${reps
    .map((r) => {
      const symLbl = r.underlying || r.display || r.symbol;
      const targetSym = r.mode === "perps" ? r.symbol : (r.xstock || symLbl);
      const delta = r.score_delta != null ? ` (${r.score_delta >= 0 ? "+" : ""}${r.score_delta})` : "";
      const metricTxt =
        r.mode === "perps"
          ? `${(r.side || "").toUpperCase()} · ${r.expected_r >= 0 ? "+" : ""}${r.expected_r ?? "–"}R · EV ${fmtSignedEur(r.ev_eur)}`
          : `Target +${r.upside_pct ?? "–"}% · EV ${fmtPct(r.ev_pct, 1, true)}`;
      const canSwap = Boolean(fromPos && ((venue === "derivatives" && r.mode === "perps") || (venue === "spot" && r.mode !== "perps")));
      return `<div class="swap-item">
        <div class="swap-top">
          <div>
            <b>${esc(symLbl)}</b> ${r.side ? `<span class="side ${esc(r.side)}">${esc(r.side).toUpperCase()}</span>` : ""}
            <span class="mini muted">${esc(metricTxt)}</span>
          </div>
          <div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap">
            <span class="mini up"><b>${r.score}</b>${delta}</span>
            ${canSwap ? `<button type="button" class="mini-btn act-primary" data-rep-qswap="${esc(targetSym)}" data-rep-fvenue="${esc(venue)}" data-rep-fsym="${esc(fromSym)}" data-rep-side="${esc(r.side || "long")}">Swap</button>` : ""}
            ${canSwap ? `<button type="button" class="mini-btn" data-rep-mswap="${esc(targetSym)}" data-rep-fvenue="${esc(venue)}" data-rep-fsym="${esc(fromSym)}" data-rep-side="${esc(r.side || "long")}">Chart</button>` : ""}
            <button type="button" class="mini-btn" data-inspect-crash="${esc(r.mode === "perps" ? r.symbol : symLbl)}" data-inspect-mode="${esc(r.mode)}" title="Inspect in Crash Dips">${icon("arrowUpRight")}</button>
          </div>
        </div>
      </div>`;
    })
    .join("")}</div>`;

  if (openByDefault) {
    return `<div class="wb-card"><h4>Crash Dips Replacements for ${esc(currentName)}</h4>${listHtml}</div>`;
  }
  return `<details class="pf-more"><summary>${icon("chevron")}Crash Dips alternatives (${reps.length})</summary><div class="pf-more-body">${listHtml}</div></details>`;
}

function buildHealthSummaryText(counts) {
  const issues = [];
  if (counts.missing_stops) issues.push(`${counts.missing_stops} no stop`);
  if (counts.close_rotate) issues.push(`${counts.close_rotate} close/rotate`);
  if (counts.watch_trim) issues.push(`${counts.watch_trim} reduce/trim`);
  return issues.length ? issues.join(" · ") : "All positions protected";
}

// ---------- Main Render ----------
function renderPortfolio() {
  const root = $("#portfolioView");
  if (!root) return;
  const d = pstate.data;
  const creds = d?.credentials || pstate.status?.credentials || {};

  if (!creds.any_configured && !d?.connected) {
    root.innerHTML = `
      <div class="pf-shell">
        <section class="context pf-hero">
          <div class="ctx-lead">
            <div class="phase-row"><span class="spot-badge">Kraken Pro</span></div>
            <h1>Portfolio</h1>
            <p>Connect read-only Kraken Pro API keys to track balances, risk, and Crash Dips ideas.</p>
          </div>
        </section>
        <section class="crash-workbench" id="pfSetupSlot"></section>
      </div>
    `;
    renderKrakenKeysControls($("#pfSetupSlot"));
    return;
  }

  if (!d || (!d.connected && creds.any_configured)) {
    root.innerHTML = `
      <div class="pf-shell">
        <section class="context pf-hero">
          <div class="ctx-lead">
            <h1>Portfolio</h1>
            <p>${pstate.syncing ? "Syncing live Kraken Pro balances and positions…" : "Ready to sync Kraken Pro."}</p>
          </div>
          <div class="crash-ctrl">
            <button type="button" class="scan" id="pfSyncNowBtn">${icon("refresh")}Sync</button>
            <button type="button" class="ghost" id="pfToggleKeysBtn">${icon("gear")}Keys</button>
          </div>
        </section>
        ${pstate.showKeysPanel ? `<section class="crash-workbench" id="pfKeysDrawerSlot"></section>` : ""}
      </div>
    `;
    if (pstate.showKeysPanel) renderKrakenKeysControls($("#pfKeysDrawerSlot"));
    $("#pfSyncNowBtn")?.addEventListener("click", syncPortfolioNow);
    $("#pfToggleKeysBtn")?.addEventListener("click", () => {
      pstate.showKeysPanel = !pstate.showKeysPanel;
      renderPortfolio();
    });
    return;
  }

  const comb = d.combined || {};
  const spot = d.spot || {};
  const spotSum = spot.summary || {};
  const deriv = d.derivatives || {};
  const derivAcct = deriv.account || {};
  const audit = d.audit || {};
  const cs = d.crash_scans || {};
  const counts = audit.action_counts || {};
  const venueErrs = Object.entries(d.venue_errors || {});
  const allWarnings = [...(spot.warnings || []), ...(deriv.warnings || [])];

  const hasBasicOnly =
    (spot.positions || []).some((p) => p.asset_type !== "fiat" && p.asset_type !== "stablecoin" && p.analysis_depth === "basic") ||
    (deriv.positions || []).some((p) => p.analysis_depth === "basic");

  const modeSwitch = `<div class="mode-switch" role="group" aria-label="Portfolio venue filter">
    <button type="button" data-pfmode="all" class="${pstate.viewMode === "all" ? "on" : ""}">All</button>
    <button type="button" data-pfmode="derivatives" class="${pstate.viewMode === "derivatives" ? "on" : ""}">Derivatives (${derivAcct.position_count || 0})</button>
    <button type="button" data-pfmode="spot" class="${pstate.viewMode === "spot" ? "on" : ""}">Spot (${spotSum.position_count || 0})</button>
  </div>`;

  const stamp = comb.analyzed_at
    ? `Analyzed ${ago(comb.analyzed_at)}`
    : comb.synced_at
      ? `${hasBasicOnly ? "Basic · " : ""}Synced ${ago(comb.synced_at)}`
      : "";

  const connDots = `<div class="pf-conn-dots">
    <span class="pf-conn-dot ${comb.spot_connected ? "on" : ""}"><i></i>Spot</span>
    <span class="pf-conn-dot ${comb.futures_connected ? "on" : ""}"><i></i>Futures</span>
  </div>`;

  const allocSegments = buildAllocBarHtml(d);
  const showSpotKpi = comb.spot_connected && ((spotSum.total_value_eur || 0) > 1.0 || !comb.futures_connected);
  const showVenueSplit = (spotSum.total_value_eur || 0) > 1.0 && (derivAcct.margin_equity_eur || 0) > 1.0;

  const missingCrashScans = !cs.spot_count || !cs.perp_count;
  const crashScanBanner = missingCrashScans
    ? `<div class="pf-scan-banner">
        <span>Crash Dips scans power replacements:</span>
        ${!cs.spot_count ? `<button type="button" class="mini-btn" data-run-crash="spot">Scan Spot</button>` : `<span class="mini up">Spot ready (${cs.spot_count})</span>`}
        ${!cs.perp_count ? `<button type="button" class="mini-btn" data-run-crash="perps">Scan Perps</button>` : `<span class="mini up">Perps ready (${cs.perp_count})</span>`}
      </div>`
    : "";

  const kpisHtml = `
    <div class="pf-kpis">
      <div class="pf-kpi">
        <div class="k">Total Value</div>
        <div class="v">${fmtEur(comb.total_value_eur, 2)}</div>
        <div class="s">${showVenueSplit ? `Spot ${fmtEur(spotSum.total_value_eur, 0)} · Perps ${fmtEur(derivAcct.margin_equity_eur, 0)}` : fmtPx(comb.total_value_usd)}</div>
      </div>
      <div class="pf-kpi">
        <div class="k">Unrealized P&amp;L</div>
        <div class="v ${cls(comb.total_unrealized_pnl_eur)}">${fmtSignedEur(comb.total_unrealized_pnl_eur)}</div>
        <div class="s">${comb.total_unrealized_pnl_pct != null ? fmtPct(comb.total_unrealized_pnl_pct, 2, true) : "Partial cost basis"}</div>
      </div>
      ${comb.futures_connected ? `<div class="pf-kpi">
        <div class="k">Free Margin</div>
        <div class="v">${fmtEur(derivAcct.available_margin_eur, 2)}</div>
        <div class="s">Util ${fmtNum(derivAcct.margin_utilization_pct, 0)}% · ${fmtNum(derivAcct.account_leverage, 1)}x · <span class="${cls(derivAcct.est_daily_funding_eur)}">${fmtSignedEur(derivAcct.est_daily_funding_eur)}/d</span></div>
      </div>` : ""}
      ${showSpotKpi ? `<div class="pf-kpi">
        <div class="k">Spot Cash</div>
        <div class="v">${fmtEur(spotSum.cash_value_eur, 0)}</div>
        <div class="s">${fmtNum(spotSum.cash_pct, 0)}% cash (target ${audit.target_cash_pct ?? 20}%)</div>
      </div>` : ""}
      <div class="pf-kpi">
        <div class="k">Health</div>
        <div class="v">${healthBadgeHtml({ health_score: comb.overall_health_score, health_status: comb.overall_health_status })}</div>
        <div class="s">${esc(buildHealthSummaryText(counts))}</div>
      </div>
    </div>
  `;

  root.innerHTML = `
    <div class="pf-shell">
      <section class="crash-macro pf-hero">
        <div class="pf-head">
          <div class="pf-head-left">
            <h1>Portfolio</h1>
            ${modeSwitch}
            ${connDots}
            ${stamp ? `<span class="mini muted">${esc(stamp)}</span>` : ""}
          </div>
          <div class="pf-head-right">
            <button type="button" class="ghost" id="pfSyncBtn">${pstate.syncing ? "Syncing…" : `${icon("refresh")}Sync`}</button>
            <button type="button" class="scan ${pstate.analyzing ? "running" : ""}" id="pfAnalyzeBtn"><span class="scan-label">${pstate.analyzing ? "Cancel" : "Analyze"}</span></button>
            <button type="button" class="ghost" id="pfSyncCapBtn" title="Sync Kraken balances to Remora capital settings">Sync Cap</button>
            <button type="button" class="ghost" id="pfKeysBtn">${icon("gear")}Keys</button>
          </div>
        </div>

        ${venueErrs.length ? `<div class="wb-err" style="margin-top:10px">${venueErrs.map(([v, msg]) => `<b>${esc(v)}:</b> ${esc(msg)}`).join("<br>")}</div>` : ""}
        ${allWarnings.length ? `<div class="wk-note warn-t">${allWarnings.slice(0, 2).map(esc).join(" · ")}</div>` : ""}
        ${pstate.keyMsg ? `<div class="wk-note up">${esc(pstate.keyMsg)}</div>` : ""}
        ${pstate.keyErr ? `<div class="wk-note down">${esc(pstate.keyErr)}</div>` : ""}

        ${kpisHtml}
        ${allocSegments ? `<div class="pf-alloc-wrap"><div class="alloc">${allocSegments}</div></div>` : ""}
        ${crashScanBanner}
      </section>

      ${pstate.showKeysPanel ? `<section class="crash-workbench" id="pfKeysDrawerSlot"></section>` : ""}
      ${renderAlertsStripHtml(d)}
      <section class="board" id="pfDerivsBoard" ${pstate.viewMode === "spot" || !comb.futures_connected ? "hidden" : ""}></section>
      <section class="board" id="pfSpotBoard" ${pstate.viewMode === "derivatives" || !comb.spot_connected ? "hidden" : ""}></section>
      ${renderInsightsHtml(d)}
      ${renderOrdersLogHtml()}
    </div>
  `;

  if (pstate.showKeysPanel) renderKrakenKeysControls($("#pfKeysDrawerSlot"));
  bindHeroEvents(root);
  if (pstate.viewMode !== "spot" && comb.futures_connected) renderDerivsBoard();
  if (pstate.viewMode !== "derivatives" && comb.spot_connected) renderSpotBoard();
}

function buildAllocBarHtml(d) {
  const comb = d.combined || {};
  const tot = Math.max(1.0, comb.total_value_eur || 0);
  const segs = [];
  for (const p of (d.spot?.positions || []).slice(0, 8)) {
    if ((p.value_eur || 0) < 1) continue;
    const w = Math.max(3, (p.value_eur / tot) * 100);
    const c = p.asset_type === "fiat" || p.asset_type === "stablecoin" ? "acc-seg" : "long";
    segs.push(
      `<div class="seg ${c}" style="width:${w}%" data-pfjump-venue="spot" data-pfjump-sym="${esc(p.asset)}" title="Spot ${esc(p.display)}: ${fmtEur(p.value_eur)}">${esc(p.display)} <small>${p.value_eur.toFixed(0)}€</small></div>`
    );
  }
  for (const p of (d.derivatives?.positions || []).slice(0, 6)) {
    const mgn = p.margin_used_eur || 0;
    if (mgn < 1) continue;
    const w = Math.max(3, (mgn / tot) * 100);
    segs.push(
      `<div class="seg ${p.side}" style="width:${w}%" data-pfjump-venue="derivatives" data-pfjump-sym="${esc(p.symbol)}" title="Perp ${esc(p.display)} (${p.side.toUpperCase()}): Margin ${fmtEur(mgn)} @ ${p.leverage}x">${esc(p.display)} <small>${p.side === "long" ? "L" : "S"} ${mgn.toFixed(0)}€</small></div>`
    );
  }
  if (!segs.length) return "";
  const freeMgn = d.derivatives?.account?.available_margin_eur || 0;
  return `${segs.join("")}${freeMgn > 1 ? `<div class="free">${fmtEur(freeMgn, 0)} free</div>` : ""}`;
}

function renderAlertsStripHtml(d) {
  const alerts = d.audit?.alerts || [];
  if (!alerts.length) return "";
  return `<div class="pf-alert-strip">${alerts
    .slice(0, 3)
    .map((a) => {
      const isMissingStops = a.venue === "derivatives" && String(a.title || "").toLowerCase().includes("without a stop");
      const firstSym = String(a.symbol || "").split(",")[0].trim();
      const hasSingleSym = Boolean(a.symbol && a.symbol !== "MARGIN" && !a.symbol.includes(",") && (a.venue === "derivatives" || a.venue === "spot"));
      return `<div class="pf-alert-row sev-${esc(a.severity)}">
        <div class="pf-alert-msg">
          ${icon("warn")}
          <b>${esc(a.title)}</b>
          ${!isMissingStops && a.detail ? `<span class="mini muted">${esc(a.detail)}</span>` : ""}
        </div>
        <div class="pf-alert-cta">
          ${isMissingStops ? `<button type="button" class="mini-btn act-primary" data-pf-protect-all="1">${icon("bolt")}Add All Stops</button>` : ""}
          ${hasSingleSym ? `<button type="button" class="mini-btn" data-pf-open-sym="${esc(firstSym)}" data-pf-open-venue="${esc(a.venue)}">Adjust</button>` : ""}
        </div>
      </div>`;
    })
    .join("")}</div>`;
}

function renderInsightsHtml(d) {
  const audit = d.audit || {};
  const rawSwaps = audit.top_swaps || [];
  const idle = audit.idle_cash_ideas || [];
  const ai = d.ai_brief;

  // Order swaps by urgency (close/reduce first), max 3 rows
  const prio = { close: 0, close_rotate: 1, rotate: 2, reduce: 3, trim: 4, set_stop: 5 };
  const swaps = [...rawSwaps].sort((a, b) => (prio[a.current_action] ?? 9) - (prio[b.current_action] ?? 9)).slice(0, 3);
  pstate._auditSwaps = swaps;
  pstate._auditIdle = idle;

  if (!ai && !swaps.length && !idle.length) return "";

  const aiHtml = ai
    ? `<details class="pf-ai-fold">
        <summary>
          <span class="pf-ai-sum-left">${icon("spark")} <b>AI Brief</b> · ${esc(ai.headline || ai.overall_verdict)}</span>
          <span class="pf-ai-sum-right"><span class="arch-pill">${esc((ai.overall_verdict || "").replace("_", " "))}</span>${icon("chevron")}</span>
        </summary>
        <div class="pf-ai-body">
          <p>${esc(ai.executive_summary || "")}</p>
          ${(ai.top_actions || []).length ? `<ul>${ai.top_actions.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}
          ${ai.macro_risk_note ? `<div class="mini muted">${esc(ai.macro_risk_note)}</div>` : ""}
        </div>
      </details>`
    : "";

  const oppsHtml = swaps.length || idle.length
    ? `<section class="crash-workbench pf-opp-sec">
        <div class="pf-subhead"><h3>Opportunities</h3><span class="mini muted">From Crash Dips</span></div>
        <div class="pf-opp-list">
          ${swaps
            .map((sw, idx) => {
              const rep = sw.replacement || {};
              const repSym = rep.underlying || rep.display || rep.symbol;
              const canDirectSwap = (sw.venue === "derivatives" && rep.mode === "perps") || (sw.venue === "spot" && rep.mode !== "perps");
              const edgeTxt = rep.mode === "perps" && rep.expected_r != null
                ? `Score ${rep.score} · ${rep.expected_r >= 0 ? "+" : ""}${rep.expected_r}R`
                : `Score ${rep.score}${rep.upside_pct != null ? ` · +${rep.upside_pct}%` : ""}`;
              return `<div class="pf-opp-row">
                <div class="pf-opp-main">
                  <b>${esc(sw.current_display)}</b>
                  ${sw.current_side ? `<span class="side ${esc(sw.current_side)}">${esc(sw.current_side).toUpperCase()}</span>` : ""}
                  <span class="muted">→</span>
                  <b class="up">${esc(repSym)}</b>
                  ${rep.side ? `<span class="side ${esc(rep.side)}">${esc(rep.side).toUpperCase()}</span>` : ""}
                  <span class="mini muted">${esc(edgeTxt)}</span>
                </div>
                <div class="pf-opp-acts">
                  ${canDirectSwap ? `<button type="button" class="mini-btn act-primary" data-pf-qswap="${idx}">Swap</button>` : ""}
                  ${canDirectSwap ? `<button type="button" class="mini-btn" data-pf-mswap="${idx}">Chart</button>` : ""}
                  <button type="button" class="mini-btn" data-inspect-crash="${esc(rep.mode === "perps" ? rep.symbol : repSym)}" data-inspect-mode="${esc(rep.mode)}" title="Inspect in Crash Dips">${icon("arrowUpRight")}</button>
                </div>
              </div>`;
            })
            .join("")}
          ${idle
            .slice(0, 3)
            .map(
              (c, idx) => `<div class="pf-opp-row">
                <div class="pf-opp-main">
                  <span class="arch-pill">Idle Cash</span>
                  <b>${esc(c.underlying)}</b>
                  <span class="mini muted">Score ${c.score} · Target +${c.upside_pct ?? "–"}%</span>
                </div>
                <div class="pf-opp-acts">
                  <button type="button" class="mini-btn act-primary" data-pf-qidle="${idx}">Buy T1 (${fmtEur(Math.round((c.suggested_eur || 150) * 0.4), 0)})</button>
                  <button type="button" class="mini-btn" data-pf-midle="${idx}">Chart</button>
                  <button type="button" class="mini-btn" data-inspect-crash="${esc(c.underlying)}" data-inspect-mode="spot" title="Inspect in Crash Dips">${icon("arrowUpRight")}</button>
                </div>
              </div>`
            )
            .join("")}
        </div>
      </section>`
    : "";

  return `${aiHtml}${oppsHtml}`;
}

function renderOrdersLogHtml() {
  const rows = pstate.orderLog || [];
  if (!rows.length) return "";
  return `<section class="pf-orders-sec">
    <div class="pf-subhead">
      <span class="mini muted"><b>Order History</b> (${rows.length})</span>
      <button type="button" class="mini-btn" id="pfToggleOrdersBtn">${pstate.showOrdersLog ? "Hide" : "Show"}</button>
    </div>
    ${pstate.showOrdersLog ? `<div class="table-wrap" style="margin-top:8px">
      <table class="kv">
        <tr><th>Time</th><th>Mode</th><th>Venue</th><th>Symbol</th><th>Action</th><th>Side</th><th class="num">Size</th><th class="num">Price</th><th>Status</th><th>Detail</th></tr>
        ${rows.map((o) => `<tr>
          <td class="mini">${o.ts ? new Date(o.ts * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "–"}</td>
          <td><span class="arch-pill">${o.dry_run ? "DRY" : "LIVE"}</span></td>
          <td>${esc(o.venue)}</td>
          <td><b>${esc(o.symbol)}</b></td>
          <td>${esc(o.action)}</td>
          <td>${o.side ? `<span class="side ${esc(o.side)}">${esc(o.side).toUpperCase()}</span>` : "–"}</td>
          <td class="num">${o.size != null ? fmtQty(o.size) : "–"}</td>
          <td class="num">${o.price != null ? fmtPx(o.price) : "–"}</td>
          <td class="${o.status === "error" ? "down" : "up"}">${esc(o.status)}</td>
          <td class="mini muted">${esc(o.error || o.order_id || "")}</td>
        </tr>`).join("")}
      </table>
    </div>` : ""}
  </section>`;
}

// ---------- Derivatives Positions Table & Detail ----------
function filteredDerivRows() {
  const rows = [...(pstate.data?.derivatives?.positions || [])];
  const { kind, q } = pstate.derivFilter;
  const qq = q.trim().toLowerCase();
  const out = rows.filter((p) => {
    if (qq) {
      const hay = `${p.symbol} ${p.display} ${p.name} ${p.side}`.toLowerCase();
      if (!hay.includes(qq)) return false;
    }
    const act = p.health?.action || "hold";
    if (kind === "action" && act === "hold") return false;
    if (kind === "long" && p.side !== "long") return false;
    if (kind === "short" && p.side !== "short") return false;
    if (kind === "nostop" && p.has_stop_loss) return false;
    return true;
  });
  const { key, asc } = pstate.derivSort;
  out.sort((a, b) => {
    const val = (r) => {
      switch (key) {
        case "display": return r.display;
        case "notional": return r.notional_eur;
        case "pnl": return r.unrealized_pnl_eur;
        case "roe": return r.roe_pct;
        case "liq": return r.dist_to_liq_pct;
        case "health": return r.health?.health_score;
      }
      return 0;
    };
    const va = val(a), vb = val(b);
    const d = typeof va === "string" ? String(va).localeCompare(String(vb)) : (va ?? -1e9) - (vb ?? -1e9);
    return asc ? d : -d;
  });
  return out;
}

function renderDerivsBoard() {
  const board = $("#pfDerivsBoard");
  if (!board) return;
  const all = pstate.data?.derivatives?.positions || [];
  const rows = filteredDerivRows();

  board.innerHTML = `
    <div class="filters pf-board-head">
      <b>Derivatives</b>
      <div class="chips" data-dfilter="kind">
        <button data-v="all" class="${pstate.derivFilter.kind === "all" ? "on" : ""}">All (${all.length})</button>
        <button data-v="action" class="${pstate.derivFilter.kind === "action" ? "on" : ""}">Action</button>
        <button data-v="long" class="${pstate.derivFilter.kind === "long" ? "on" : ""}">Long</button>
        <button data-v="short" class="${pstate.derivFilter.kind === "short" ? "on" : ""}">Short</button>
        <button data-v="nostop" class="${pstate.derivFilter.kind === "nostop" ? "on" : ""}">No SL</button>
      </div>
      <input type="search" id="pfDerivSearch" placeholder="Search…" value="${esc(pstate.derivFilter.q)}" autocomplete="off" />
      <div class="count">${rows.length}/${all.length}</div>
    </div>
    <div class="table-wrap">
      <table class="grid pf-grid" id="pfDerivGrid">
        <thead>
          <tr>
            <th data-dsort="display">Position</th>
            <th data-dsort="notional" class="num">Size</th>
            <th class="num">Price</th>
            <th data-dsort="pnl" class="num">P&amp;L</th>
            <th data-dsort="liq" class="num">Stop / Liq</th>
            <th data-dsort="health" class="num">Health</th>
            <th>Action</th>
          </tr>
        </thead>
        <tbody id="pfDerivRows">${rows.map(derivRowHtml).join("")}</tbody>
      </table>
      ${!all.length ? `<div class="empty"><h2>No open derivatives positions</h2><p>${fmtEur(pstate.data?.derivatives?.account?.available_margin_eur || 0)} free margin ready.</p></div>` : ""}
    </div>
  `;

  $$("[data-dsort]", board).forEach((th) => {
    th.classList.toggle("sorted", th.dataset.dsort === pstate.derivSort.key);
    th.classList.toggle("asc", th.dataset.dsort === pstate.derivSort.key && pstate.derivSort.asc);
    th.addEventListener("click", () => {
      const k = th.dataset.dsort;
      pstate.derivSort = { key: k, asc: pstate.derivSort.key === k ? !pstate.derivSort.asc : k === "display" || k === "liq" };
      renderDerivsBoard();
    });
  });
  $$("[data-dfilter] button", board).forEach((b) =>
    b.addEventListener("click", () => {
      pstate.derivFilter.kind = b.dataset.v;
      renderDerivsBoard();
    })
  );
  $("#pfDerivSearch", board)?.addEventListener("input", (e) => {
    pstate.derivFilter.q = e.target.value;
    renderDerivsBoard();
  });
  $("#pfDerivRows", board)?.addEventListener("click", (e) => {
    const dq = e.target.closest("[data-dquick]");
    if (dq) {
      e.stopPropagation();
      handleDerivQuick(dq.dataset.sym, dq.dataset.dquick);
      return;
    }
    const dm = e.target.closest("[data-dmodal]");
    if (dm) {
      e.stopPropagation();
      if (dm.dataset.dmodal === "flip") openDerivModal(dm.dataset.sym, "close_reduce", { flip: true, portion_pct: 100 });
      else openDerivModal(dm.dataset.sym, dm.dataset.dmodal);
      return;
    }
    const rq = e.target.closest("[data-rep-qswap]");
    if (rq) {
      e.stopPropagation();
      executeSwapAction(rq.dataset.repFvenue, rq.dataset.repFsym, rq.dataset.repQswap, rq.dataset.repSide || "long", false);
      return;
    }
    const rm = e.target.closest("[data-rep-mswap]");
    if (rm) {
      e.stopPropagation();
      executeSwapAction(rm.dataset.repFvenue, rm.dataset.repFsym, rm.dataset.repMswap, rm.dataset.repSide || "long", true);
      return;
    }
    const cn = e.target.closest("[data-pf-cancel]");
    if (cn) {
      e.stopPropagation();
      cancelKrakenOrder(cn.dataset.pfCancel, cn.dataset.oid, cn.dataset.osym);
      return;
    }
    const inspect = e.target.closest("[data-inspect-crash]");
    if (inspect) {
      e.stopPropagation();
      pstate.callbacks.onInspectInCrash?.(inspect.dataset.inspectCrash, inspect.dataset.inspectMode || "perps");
      return;
    }
    const tr = e.target.closest("tr.row");
    if (tr) {
      const sym = tr.dataset.dsym;
      if (pstate.derivOpen.has(sym)) pstate.derivOpen.delete(sym);
      else pstate.derivOpen.add(sym);
      renderDerivsBoard();
    }
  });
  rows.forEach((p) => {
    if (pstate.derivOpen.has(p.symbol) && p.analysis) {
      drawPortfolioPerpChart(`pfDChart_${p.symbol}`, p);
    }
  });
}

function derivRowHtml(p) {
  const h = p.health || {};
  const isOpen = pstate.derivOpen.has(p.symbol);
  const stopTxt = p.has_stop_loss
    ? `<span class="up">SL ${fmtPx(p.stop_loss_price)}</span>`
    : `<span class="down">No Stop</span>`;
  const quickSlBtn = !p.has_stop_loss && h.recommended_stop
    ? `<button type="button" class="mini-btn act-primary" data-dquick="sl" data-sym="${esc(p.symbol)}" title="Add suggested stop-loss (${fmtPx(h.recommended_stop)})">+SL</button>`
    : "";

  return `<tr class="row ${isOpen ? "open" : ""}" data-dsym="${esc(p.symbol)}">
    <td>
      <div class="pf-pos-cell" title="${esc(p.symbol)} · ${esc(p.name)}">
        <b>${esc(p.display)}</b>
        <span class="side ${p.side}">${p.side.toUpperCase()}</span>
        <span class="muted">${p.leverage}x</span>
      </div>
    </td>
    <td class="num"><b>${fmtEur(p.notional_eur, 0)}</b><span class="exp-pct">${fmtQty(p.size)} qty</span></td>
    <td class="num"><b>${fmtPx(p.mark_price)}</b><span class="exp-pct">Entry ${fmtPx(p.entry_price)} (${fmtPct(p.price_change_pct, 1, true)})</span></td>
    <td class="num ${cls(p.unrealized_pnl_eur)}"><b>${fmtSignedEur(p.unrealized_pnl_eur)}</b><span class="exp-pct">${fmtPct(p.roe_pct, 1, true)} ROE</span></td>
    <td class="num">${stopTxt}<span class="exp-pct ${(p.dist_to_liq_pct ?? 99) < 10 ? "down" : ""}">Liq ${p.dist_to_liq_pct != null ? p.dist_to_liq_pct + "%" : "–"}</span></td>
    <td class="num">${healthBadgeHtml(h)}${h.thesis_score != null && h.execution_score != null ? `<span class="exp-pct">Edge ${Math.round(h.thesis_score)} · Risk ${Math.round(h.execution_score)}</span>` : ""}</td>
    <td><div class="pf-row-acts">${actionPillHtml(h)}${quickSlBtn}<button type="button" class="mini-btn" data-dmodal="protect" data-sym="${esc(p.symbol)}">Trade</button></div></td>
  </tr>
  <tr class="detail"><td colspan="7"><div class="expander ${isOpen ? "open" : ""}"><div>${isOpen ? derivDetailHtml(p) : ""}</div></div></td></tr>`;
}

function derivDetailHtml(p) {
  const h = p.health || {};
  const an = p.analysis || {};
  const nar = an.narrative || {};
  const cat = an.catalysts || {};
  const up = h.user_side_plan;
  const op = h.opp_side_plan;
  const canBe = p.unrealized_pnl_eur > 0 && (!p.has_stop_loss || (p.side === "long" ? (p.stop_loss_price || 0) < p.entry_price : (p.stop_loss_price || 9e9) > p.entry_price));

  const actButtons = [
    !p.has_stop_loss && h.recommended_stop ? `<button type="button" class="mini-btn act-primary" data-dquick="sl" data-sym="${esc(p.symbol)}">${icon("bolt")}Add SL (${fmtPx(h.recommended_stop)})</button>` : "",
    p.has_stop_loss && !p.take_profit_price && h.recommended_target ? `<button type="button" class="mini-btn act-primary" data-dquick="sl_tp" data-sym="${esc(p.symbol)}">${icon("bolt")}Add TP (${fmtPx(h.recommended_target)})</button>` : "",
    canBe ? `<button type="button" class="mini-btn" data-dquick="be" data-sym="${esc(p.symbol)}">SL → BE</button>` : "",
    h.action === "reduce" ? `<button type="button" class="mini-btn" data-dquick="reduce35" data-sym="${esc(p.symbol)}">Reduce 35%</button>` : "",
    `<button type="button" class="mini-btn" data-dmodal="protect" data-sym="${esc(p.symbol)}">Chart &amp; Orders</button>`,
    h.flip_opportunity && op
      ? `<button type="button" class="mini-btn act-danger" data-dmodal="flip" data-sym="${esc(p.symbol)}">Flip…</button>`
      : `<button type="button" class="mini-btn act-danger" data-dmodal="close_reduce" data-sym="${esc(p.symbol)}">Close…</button>`,
    `<button type="button" class="mini-btn" data-inspect-crash="${esc(p.symbol)}" data-inspect-mode="perps" title="Open in Crash Dips">${icon("arrowUpRight")}Crash Dips</button>`,
  ].filter(Boolean).join("");

  const pros = (h.reasons_to_hold || []).slice(0, 2);
  const cons = (h.risks_and_warnings || []).slice(0, 3);
  const ptsHtml = pros.length || cons.length
    ? `<ul class="pf-pts">${pros.map((x) => `<li class="pro">${esc(x)}</li>`).join("")}${cons.map((x) => `<li class="con">${esc(x)}</li>`).join("")}</ul>`
    : "";

  const repsHtml = renderReplacementsHtml(p.replacements, p.display, p, "derivatives", Boolean(h.needs_replacement));

  return `<div class="panel pf-detail">
    <div class="pf-detail-head">
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        ${actionPillHtml(h)}
        ${healthBadgeHtml(h)}
        <span class="pf-next">${esc(h.next_step || h.summary || "")}</span>
      </div>
      <div class="pf-detail-btns">${actButtons}</div>
    </div>

    <div class="verdict">
      ${renderSubScoreBars(h.sub_scores, [
        ["edge_alignment", "Directional Edge", "40%"],
        ["risk_safety", "Stop & Liq Safety", "25%"],
        ["market_structure", "Structure", "20%"],
        ["carry_health", "Funding", "15%"],
      ])}

      ${ptsHtml}

      ${an.score != null ? `<details class="pf-more">
        <summary>${icon("chevron")}Thesis &amp; Side Model (${an.score}/100${an.archetype ? ` · ${esc(an.archetype)}` : ""})</summary>
        <div class="pf-more-body">
          ${nar.thesis ? `<p class="mini" style="margin:0 0 8px">${esc(nar.thesis)}</p>` : ""}
          ${(cat.red_flags || []).length ? `<div class="flags">${cat.red_flags.map((rf) => `<span>${icon("warn")} ${esc(rf.label)}</span>`).join("")}</div>` : ""}
          ${up || op ? `<table class="kv">
            <tr><th>Side</th><th class="num">E[R]</th><th class="num">Win</th><th class="num">Safe Lev</th><th class="num">EV</th></tr>
            ${up ? `<tr><td><span class="side ${p.side}">YOUR ${p.side.toUpperCase()}</span></td><td class="num ${cls(up.expected_r)}">${up.expected_r >= 0 ? "+" : ""}${up.expected_r}R</td><td class="num">${(up.p_win * 100).toFixed(0)}%</td><td class="num">${up.leverage}x</td><td class="num ${cls(up.ev_eur)}">${fmtSignedEur(up.ev_eur)}</td></tr>` : ""}
            ${op ? `<tr><td><span class="side ${p.side === "long" ? "short" : "long"}">OPP ${p.side === "long" ? "SHORT" : "LONG"}</span></td><td class="num ${cls(op.expected_r)}">${op.expected_r >= 0 ? "+" : ""}${op.expected_r}R</td><td class="num">${(op.p_win * 100).toFixed(0)}%</td><td class="num">${op.leverage}x</td><td class="num ${cls(op.ev_eur)}">${fmtSignedEur(op.ev_eur)}</td></tr>` : ""}
          </table>` : ""}
        </div>
      </details>` : ""}

      ${repsHtml}
    </div>

    <div class="ticket">
      <div class="ladder">
        <span class="lbl">Target</span><span class="px up">${fmtPx(p.take_profit_price || h.recommended_target)}</span><span class="pct muted">${p.take_profit_price ? "Active TP" : "Suggested"}</span>
        <span class="lbl">Mark</span><span class="px">${fmtPx(p.mark_price)}</span><span class="pct ${cls(p.price_change_pct)}">${fmtPct(p.price_change_pct, 2, true)}</span>
        <span class="lbl">Entry</span><span class="px">${fmtPx(p.entry_price)}</span><span class="pct muted">${p.hold_hours != null ? `${p.hold_hours}h` : ""}</span>
        <span class="lbl">Stop-Loss</span><span class="px ${p.has_stop_loss ? "down" : "warn-t"}">${fmtPx(p.stop_loss_price || h.recommended_stop)}</span><span class="pct">${p.has_stop_loss ? `${p.dist_to_stop_pct}% away` : "Missing · Rec SL"}</span>
        <span class="lbl">Liquidation</span><span class="px down">${fmtPx(p.est_liquidation)}</span><span class="pct">${p.dist_to_liq_pct != null ? `${p.dist_to_liq_pct}% buffer` : "–"}</span>
      </div>
      <div class="terms">
        <div><div class="k">Margin</div><div class="v">${fmtEur(p.margin_used_eur)}</div></div>
        <div><div class="k">Funding/d</div><div class="v ${cls(p.est_daily_funding_eur)}">${fmtSignedEur(p.est_daily_funding_eur)}</div></div>
        <div><div class="k">Loss @ SL</div><div class="v down">${p.loss_at_stop_eur != null ? `−${fmtEur(p.loss_at_stop_eur)}` : "Uncapped"}</div></div>
      </div>
      ${(p.open_orders || []).length ? `<div class="wb-card">
        <h4>Open Orders</h4>
        <table class="kv">
          <tr><th>Type</th><th class="num">Price</th><th class="num">Size</th><th class="num"></th></tr>
          ${p.open_orders.map((o) => `<tr>
            <td>${esc(o.side)} ${esc(o.order_type)}${o.reduce_only ? " RO" : ""}</td>
            <td class="num">${fmtPx(o.stop_price || o.limit_price)}</td>
            <td class="num">${fmtQty(o.unfilled_size)}</td>
            <td class="num"><button type="button" class="mini-btn act-danger" data-pf-cancel="derivatives" data-oid="${esc(o.order_id)}" data-osym="${esc(p.symbol)}">Cancel</button></td>
          </tr>`).join("")}
        </table>
      </div>` : ""}
      ${an.chart_4h?.length ? `<div class="chart"><svg id="pfDChart_${esc(p.symbol)}"></svg></div>` : ""}
    </div>
  </div>`;
}

// ---------- Spot Holdings Table & Detail ----------
function filteredSpotRows() {
  const spot = pstate.data?.spot || {};
  const list = pstate.spotFilter.hideDust
    ? [...(spot.positions || [])]
    : [...(spot.positions || []), ...(spot.dust_positions || [])];
  const { kind, q } = pstate.spotFilter;
  const qq = q.trim().toLowerCase();
  const out = list.filter((p) => {
    if (qq) {
      const hay = `${p.asset} ${p.display} ${p.underlying} ${p.xstock || ""} ${p.asset_type}`.toLowerCase();
      if (!hay.includes(qq)) return false;
    }
    const act = p.health?.action || "hold";
    if (kind === "action" && !["close", "rotate", "trim", "deploy_excess"].includes(act)) return false;
    if (kind === "xstock" && p.asset_type !== "xstock") return false;
    if (kind === "crypto" && p.asset_type !== "crypto" && p.asset_type !== "commodity") return false;
    if (kind === "cash" && p.asset_type !== "fiat" && p.asset_type !== "stablecoin") return false;
    return true;
  });
  const { key, asc } = pstate.spotSort;
  out.sort((a, b) => {
    const val = (r) => {
      switch (key) {
        case "asset": return r.display;
        case "value": return r.value_eur;
        case "pnl": return r.unrealized_pnl_eur;
        case "health": return r.health?.health_score;
      }
      return 0;
    };
    const va = val(a), vb = val(b);
    const d = typeof va === "string" ? String(va).localeCompare(String(vb)) : (va ?? -1e9) - (vb ?? -1e9);
    return asc ? d : -d;
  });
  return out;
}

function renderSpotBoard() {
  const board = $("#pfSpotBoard");
  if (!board) return;
  const spot = pstate.data?.spot || {};
  const spotSum = spot.summary || {};
  const futConn = Boolean(pstate.data?.combined?.futures_connected);
  const totalCount = (spot.positions || []).length;
  const dustCount = (spot.dust_positions || []).length;

  // In "All" mode when Futures is active and Spot is empty (< 1 €), collapse Spot into a quiet strip
  if (pstate.viewMode === "all" && futConn && totalCount === 0 && (spotSum.total_value_eur || 0) <= 1.0) {
    board.innerHTML = `<div class="pf-empty-strip">
      <span><b>Spot</b> · 0 positions${dustCount ? ` (${dustCount} dust &lt; 1 €)` : ""}</span>
      <button type="button" class="mini-btn" id="pfShowSpotBtn">Show Spot</button>
    </div>`;
    $("#pfShowSpotBtn", board)?.addEventListener("click", () => {
      pstate.viewMode = "spot";
      pstate.spotFilter.kind = "all";
      pstate.spotFilter.hideDust = false;
      renderPortfolio();
    });
    return;
  }

  const rows = filteredSpotRows();
  board.innerHTML = `
    <div class="filters pf-board-head">
      <b>Spot</b>
      <div class="chips" data-sfilter="kind">
        <button data-v="all" class="${pstate.spotFilter.kind === "all" ? "on" : ""}">All (${totalCount})</button>
        <button data-v="action" class="${pstate.spotFilter.kind === "action" ? "on" : ""}">Action</button>
        <button data-v="xstock" class="${pstate.spotFilter.kind === "xstock" ? "on" : ""}">xStocks</button>
        <button data-v="crypto" class="${pstate.spotFilter.kind === "crypto" ? "on" : ""}">Crypto</button>
        <button data-v="cash" class="${pstate.spotFilter.kind === "cash" ? "on" : ""}">Cash</button>
      </div>
      <label class="mini muted" style="display:inline-flex;align-items:center;gap:5px;cursor:pointer">
        <input type="checkbox" id="pfHideDustChk" ${pstate.spotFilter.hideDust ? "checked" : ""} /> Hide dust (&lt;1€)
      </label>
      <input type="search" id="pfSpotSearch" placeholder="Search…" value="${esc(pstate.spotFilter.q)}" autocomplete="off" />
      <div class="count">${rows.length}</div>
    </div>
    <div class="table-wrap">
      <table class="grid pf-grid" id="pfSpotGrid">
        <thead>
          <tr>
            <th data-ssort="asset">Asset</th>
            <th data-ssort="value" class="num">Value</th>
            <th class="num">Price</th>
            <th data-ssort="pnl" class="num">P&amp;L</th>
            <th data-ssort="health" class="num">Health</th>
            <th>Action</th>
          </tr>
        </thead>
        <tbody id="pfSpotRows">${rows.map(spotRowHtml).join("")}</tbody>
      </table>
      ${!rows.length ? `<div class="empty"><h2>No Spot holdings</h2><p>${dustCount ? `${dustCount} dust balances hidden (<1 €).` : "Spot balance is empty."}</p></div>` : ""}
    </div>
  `;

  $$("[data-ssort]", board).forEach((th) => {
    th.classList.toggle("sorted", th.dataset.ssort === pstate.spotSort.key);
    th.classList.toggle("asc", th.dataset.ssort === pstate.spotSort.key && pstate.spotSort.asc);
    th.addEventListener("click", () => {
      const k = th.dataset.ssort;
      pstate.spotSort = { key: k, asc: pstate.spotSort.key === k ? !pstate.spotSort.asc : k === "asset" };
      renderSpotBoard();
    });
  });
  $$("[data-sfilter] button", board).forEach((b) =>
    b.addEventListener("click", () => {
      pstate.spotFilter.kind = b.dataset.v;
      renderSpotBoard();
    })
  );
  $("#pfHideDustChk", board)?.addEventListener("change", (e) => {
    pstate.spotFilter.hideDust = e.target.checked;
    renderSpotBoard();
  });
  $("#pfSpotSearch", board)?.addEventListener("input", (e) => {
    pstate.spotFilter.q = e.target.value;
    renderSpotBoard();
  });
  $("#pfSpotRows", board)?.addEventListener("click", (e) => {
    const sq = e.target.closest("[data-squick]");
    if (sq) {
      e.stopPropagation();
      handleSpotQuick(sq.dataset.asset, sq.dataset.squick);
      return;
    }
    const sm = e.target.closest("[data-smodal]");
    if (sm) {
      e.stopPropagation();
      openSpotModal(sm.dataset.asset, sm.dataset.smodal);
      return;
    }
    const rq = e.target.closest("[data-rep-qswap]");
    if (rq) {
      e.stopPropagation();
      executeSwapAction(rq.dataset.repFvenue, rq.dataset.repFsym, rq.dataset.repQswap, rq.dataset.repSide || "long", false);
      return;
    }
    const rm = e.target.closest("[data-rep-mswap]");
    if (rm) {
      e.stopPropagation();
      executeSwapAction(rm.dataset.repFvenue, rm.dataset.repFsym, rm.dataset.repMswap, rm.dataset.repSide || "long", true);
      return;
    }
    const cn = e.target.closest("[data-pf-cancel]");
    if (cn) {
      e.stopPropagation();
      cancelKrakenOrder(cn.dataset.pfCancel, cn.dataset.oid, cn.dataset.osym);
      return;
    }
    const inspect = e.target.closest("[data-inspect-crash]");
    if (inspect) {
      e.stopPropagation();
      pstate.callbacks.onInspectInCrash?.(inspect.dataset.inspectCrash, inspect.dataset.inspectMode || "spot");
      return;
    }
    const tr = e.target.closest("tr.row");
    if (tr) {
      const a = tr.dataset.sasset;
      if (pstate.spotOpen.has(a)) pstate.spotOpen.delete(a);
      else pstate.spotOpen.add(a);
      renderSpotBoard();
    }
  });
  rows.forEach((p) => {
    if (pstate.spotOpen.has(p.asset) && p.analysis) {
      drawPortfolioSpotChart(`pfSChart_${p.asset}`, p);
    }
  });
}

function spotRowHtml(p) {
  const h = p.health || {};
  const isCash = p.asset_type === "fiat" || p.asset_type === "stablecoin";
  const isOpen = pstate.spotOpen.has(p.asset);
  const typeLbl = { xstock: "xStock", crypto: "Crypto", commodity: "Commodity", stablecoin: "Stable", fiat: "Cash" }[p.asset_type] || p.asset_type;
  const rowTradeBtn = !isCash && p.pair
    ? `<button type="button" class="mini-btn" data-smodal="protect" data-asset="${esc(p.asset)}">Trade</button>`
    : "";

  return `<tr class="row ${isOpen ? "open" : ""}" data-sasset="${esc(p.asset)}">
    <td>
      <div class="pf-pos-cell">
        <b>${esc(p.display)}</b>
        <span class="arch-pill">${esc(typeLbl)}</span>
        ${p.staked_qty > 0 ? `<span class="trad-pill tbook">Staked</span>` : ""}
      </div>
    </td>
    <td class="num"><b>${fmtEur(p.value_eur, 2)}</b><span class="exp-pct">${fmtNum(p.weight_pct, 1)}% · ${fmtQty(p.qty)}</span></td>
    <td class="num"><b>${isCash ? fmtEur(p.price_eur, 3) : fmtPx(p.price_usd)}</b>${p.avg_entry_usd ? `<span class="exp-pct">Avg ${fmtPx(p.avg_entry_usd)}</span>` : ""}</td>
    <td class="num ${cls(p.unrealized_pnl_eur)}">${isCash ? "–" : p.unrealized_pnl_eur != null ? `<b>${fmtSignedEur(p.unrealized_pnl_eur)}</b><span class="exp-pct">${fmtPct(p.unrealized_pnl_pct, 1, true)}</span>` : `<span class="muted">–</span>`}</td>
    <td class="num">${healthBadgeHtml(h)}${!isCash && h.thesis_score != null && h.execution_score != null ? `<span class="exp-pct">Setup ${Math.round(h.thesis_score)} · Fit ${Math.round(h.execution_score)}</span>` : ""}</td>
    <td><div class="pf-row-acts">${actionPillHtml(h)}${rowTradeBtn}</div></td>
  </tr>
  <tr class="detail"><td colspan="6"><div class="expander ${isOpen ? "open" : ""}"><div>${isOpen ? spotDetailHtml(p) : ""}</div></div></td></tr>`;
}

function spotDetailHtml(p) {
  const h = p.health || {};
  const an = p.analysis || {};
  const sp = an.spot_plan;
  const nar = an.narrative || {};
  const cat = an.catalysts || {};
  const vm = an.valuation_metrics || {};
  const isCash = p.asset_type === "fiat" || p.asset_type === "stablecoin";
  const inspectSym = p.asset_type === "xstock" ? p.underlying : p.asset;
  const inspectMode = p.asset_type === "xstock" ? "spot" : "perps";
  const hasBook = !isCash && Boolean(p.pair);

  const actButtons = [
    hasBook && h.action === "hold_add" && sp?.tranches?.[1] ? `<button type="button" class="mini-btn act-primary" data-squick="t2" data-asset="${esc(p.asset)}">${icon("bolt")}Stage T2 (${fmtPx(sp.tranches[1].price)})</button>` : "",
    hasBook && h.action === "trim" && (p.available_qty || p.qty) > 0 ? `<button type="button" class="mini-btn" data-squick="trim30" data-asset="${esc(p.asset)}">Trim 30%</button>` : "",
    hasBook ? `<button type="button" class="mini-btn" data-smodal="protect" data-asset="${esc(p.asset)}">Chart &amp; SL/TP</button>` : "",
    hasBook ? `<button type="button" class="mini-btn act-danger" data-smodal="close_reduce" data-asset="${esc(p.asset)}">Sell…</button>` : "",
    !isCash ? `<button type="button" class="mini-btn" data-inspect-crash="${esc(inspectSym)}" data-inspect-mode="${inspectMode}" title="Open in Crash Dips">${icon("arrowUpRight")}Crash Dips</button>` : "",
  ].filter(Boolean).join("");

  const pros = (h.reasons_to_hold || []).slice(0, 2);
  const cons = (h.risks_and_warnings || []).slice(0, 3);
  const ptsHtml = pros.length || cons.length
    ? `<ul class="pf-pts">${pros.map((x) => `<li class="pro">${esc(x)}</li>`).join("")}${cons.map((x) => `<li class="con">${esc(x)}</li>`).join("")}</ul>`
    : "";

  const repsHtml = renderReplacementsHtml(p.replacements, p.display, p, "spot", Boolean(h.needs_replacement));

  return `<div class="panel pf-detail">
    <div class="pf-detail-head">
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        ${actionPillHtml(h)}
        ${healthBadgeHtml(h)}
        <span class="pf-next">${esc(h.next_step || h.summary || "")}</span>
      </div>
      ${actButtons ? `<div class="pf-detail-btns">${actButtons}</div>` : ""}
    </div>

    <div class="verdict">
      ${renderSubScoreBars(h.sub_scores, [
        ["setup", "Crash Dips Setup", "50%"],
        ["safety", "Safety", "25%"],
        ["portfolio_fit", "Portfolio Fit", "15%"],
        ["technical", "Technicals", "10%"],
      ])}

      ${ptsHtml}

      ${an.score != null ? `<details class="pf-more">
        <summary>${icon("chevron")}Thesis &amp; Catalysts (${an.score}/100${an.archetype ? ` · ${esc(an.archetype)}` : ""})</summary>
        <div class="pf-more-body">
          ${nar.thesis ? `<p class="mini" style="margin:0 0 8px">${esc(nar.thesis)}</p>` : ""}
          ${(cat.red_flags || []).length ? `<div class="flags">${cat.red_flags.map((rf) => `<span>${icon("warn")} ${esc(rf.label)}</span>`).join("")}</div>` : ""}
        </div>
      </details>` : ""}

      ${repsHtml}
    </div>

    <div class="ticket">
      <div class="terms">
        <div><div class="k">Available / Total</div><div class="v">${fmtQty(p.available_qty)} / ${fmtQty(p.qty)}</div></div>
        <div><div class="k">Avg Cost</div><div class="v">${p.avg_entry_usd ? fmtPx(p.avg_entry_usd) : "–"}</div></div>
        <div><div class="k">Target</div><div class="v up">${vm.target_mean ? fmtPx(vm.target_mean) : sp?.target ? fmtPx(sp.target) : "–"}</div></div>
      </div>
      ${sp ? `<div class="wb-card">
        <h4>Crash Dips Tranches</h4>
        <div class="tranches">${(sp.tranches || []).map((t) => `<div class="tr-row"><span><b>${esc(t.label)}</b></span><b>${fmtPx(t.price)}</b></div>`).join("")}</div>
      </div>` : ""}
      ${(p.open_orders || []).length ? `<div class="wb-card"><h4>Open Orders</h4><table class="kv"><tr><th>Side</th><th>Type</th><th class="num">Price</th><th class="num">Vol</th><th class="num"></th></tr>${p.open_orders.map((o) => `<tr><td>${esc(o.side)}</td><td>${esc(o.order_type)}</td><td class="num">${fmtPx(o.price)}</td><td class="num">${fmtQty(o.vol)}</td><td class="num"><button type="button" class="mini-btn act-danger" data-pf-cancel="spot" data-oid="${esc(o.order_id)}" data-osym="${esc(p.pair || p.asset)}">Cancel</button></td></tr>`).join("")}</table></div>` : ""}
      ${(an.chart?.length || an.chart_1d?.length) ? `<div class="chart"><svg id="pfSChart_${esc(p.asset)}"></svg></div>` : ""}
    </div>
  </div>`;
}

// ---------- SVG Charts ----------
function drawPortfolioSpotChart(svgId, pos) {
  const svg = document.getElementById(svgId);
  if (!svg) return;
  const an = pos.analysis || {};
  const full = an.chart || an.chart_1d || [];
  const W = Math.max(300, Math.round(svg.clientWidth || 540));
  const H = Math.round(svg.clientHeight || 190);
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  if (!full.length) return;
  const data = full.slice(-110);
  const sp = an.spot_plan || {};
  const padR = 88, padT = 10, padB = 20, plotW = W - padR;

  let lo = Math.min(...data.map((d) => d[3]));
  let hi = Math.max(...data.map((d) => d[2]));
  for (const v of [pos.avg_entry_usd, sp.target, sp.invalidation]) {
    if (v && v > 0) {
      lo = Math.min(lo, v);
      hi = Math.max(hi, v);
    }
  }
  const span = hi - lo || hi * 0.02;
  lo -= span * 0.05;
  hi += span * 0.05;
  const y = (v) => padT + (1 - (v - lo) / (hi - lo)) * (H - padT - padB);
  const cw = plotW / data.length;
  const css = getComputedStyle(document.documentElement);
  const gv = (k) => css.getPropertyValue(k).trim();
  const up = gv("--up"), down = gv("--down"), faint = gv("--faint"), grid = gv("--line-soft"), ink = gv("--bg");

  let g = "";
  const step = niceStep((hi - lo) / 5);
  for (let t = Math.ceil(lo / step) * step; t <= hi; t += step) {
    g += `<line x1="0" x2="${plotW}" y1="${y(t)}" y2="${y(t)}" stroke="${grid}" stroke-width="1"/><text x="${plotW + 6}" y="${y(t) + 4}" fill="${faint}" font-size="10.5">${fmtPx(t)}</text>`;
  }
  data.forEach((d, i) => {
    const [, o, h, l, c] = d;
    const x = i * cw + cw / 2;
    const col = c >= o ? up : down;
    g += `<line x1="${x}" x2="${x}" y1="${y(h)}" y2="${y(l)}" stroke="${col}" stroke-width="1"/><rect x="${x - cw * 0.34}" y="${y(Math.max(o, c))}" width="${Math.max(1, cw * 0.68)}" height="${Math.max(1, Math.abs(y(o) - y(c)))}" fill="${col}"/>`;
  });

  const lvls = [
    [sp.target, up, "Tgt", "4 3", ink],
    [pos.avg_entry_usd, "#f59e0b", "Avg", "2 3", ink],
    [sp.invalidation, down, "Inv", "4 3", ink],
  ].filter((x) => x[0] > 0);
  const tags = lvls.map((l) => ({ l, ty: y(l[0]) })).sort((a, b) => a.ty - b.ty);
  for (let i = 1; i < tags.length; i++) if (tags[i].ty - tags[i - 1].ty < 16) tags[i].ty = tags[i - 1].ty + 16;
  for (const { l: [val, col, lbl, dash, txt], ty } of tags) {
    g += `<line x1="0" x2="${plotW}" y1="${y(val)}" y2="${y(val)}" stroke="${col}" stroke-width="1.2" stroke-dasharray="${dash}"/><rect x="${plotW + 2}" y="${ty - 8}" width="${padR - 4}" height="15" rx="2" fill="${col}"/><text x="${plotW + 5}" y="${ty + 3}" fill="${txt}" font-size="10" font-weight="600">${lbl} ${fmtPx(val).replace("$", "")}</text>`;
  }
  svg.innerHTML = g;
}

function drawPortfolioPerpChart(svgId, pos) {
  const svg = document.getElementById(svgId);
  if (!svg) return;
  const an = pos.analysis || {};
  const full = an.chart_4h || an.chart_1d || [];
  const W = Math.max(300, Math.round(svg.clientWidth || 540));
  const H = Math.round(svg.clientHeight || 190);
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  if (!full.length) return;
  const data = full.slice(-90);
  const h = pos.health || {};
  const padR = 92, padT = 10, padB = 20, plotW = W - padR;

  const tp = pos.take_profit_price || h.recommended_target;
  const sl = pos.stop_loss_price || h.recommended_stop;
  let lo = Math.min(...data.map((d) => d[3]));
  let hi = Math.max(...data.map((d) => d[2]));
  for (const v of [pos.entry_price, tp, sl, pos.est_liquidation]) {
    if (v && v > 0) {
      lo = Math.min(lo, v);
      hi = Math.max(hi, v);
    }
  }
  const span = hi - lo || hi * 0.02;
  lo -= span * 0.05;
  hi += span * 0.05;
  const y = (v) => padT + (1 - (v - lo) / (hi - lo)) * (H - padT - padB);
  const cw = plotW / data.length;
  const css = getComputedStyle(document.documentElement);
  const gv = (k) => css.getPropertyValue(k).trim();
  const up = gv("--up"), down = gv("--down"), faint = gv("--faint"), grid = gv("--line-soft"), ink = gv("--bg");

  let g = "";
  const step = niceStep((hi - lo) / 5);
  for (let t = Math.ceil(lo / step) * step; t <= hi; t += step) {
    g += `<line x1="0" x2="${plotW}" y1="${y(t)}" y2="${y(t)}" stroke="${grid}" stroke-width="1"/><text x="${plotW + 6}" y="${y(t) + 4}" fill="${faint}" font-size="10.5">${fmtPx(t)}</text>`;
  }
  data.forEach((d, i) => {
    const [, o, hh, l, c] = d;
    const x = i * cw + cw / 2;
    const col = c >= o ? up : down;
    g += `<line x1="${x}" x2="${x}" y1="${y(hh)}" y2="${y(l)}" stroke="${col}" stroke-width="1"/><rect x="${x - cw * 0.34}" y="${y(Math.max(o, c))}" width="${Math.max(1, cw * 0.68)}" height="${Math.max(1, Math.abs(y(o) - y(c)))}" fill="${col}"/>`;
  });

  const lvls = [
    [tp, up, "TP", "4 3", ink],
    [pos.entry_price, "#6ea8fe", "Ent", "2 3", ink],
    [sl, down, pos.has_stop_loss ? "SL" : "RecSL", "4 3", ink],
    [pos.est_liquidation, "#f59e0b", "Liq", "2 2", ink],
  ].filter((x) => x[0] > 0);
  const tags = lvls.map((l) => ({ l, ty: y(l[0]) })).sort((a, b) => a.ty - b.ty);
  for (let i = 1; i < tags.length; i++) if (tags[i].ty - tags[i - 1].ty < 16) tags[i].ty = tags[i - 1].ty + 16;
  for (const { l: [val, col, lbl, dash, txt], ty } of tags) {
    g += `<line x1="0" x2="${plotW}" y1="${y(val)}" y2="${y(val)}" stroke="${col}" stroke-width="1.2" stroke-dasharray="${dash}"/><rect x="${plotW + 2}" y="${ty - 8}" width="${padR - 4}" height="15" rx="2" fill="${col}"/><text x="${plotW + 5}" y="${ty + 3}" fill="${txt}" font-size="10" font-weight="600">${lbl} ${fmtPx(val).replace("$", "")}</text>`;
  }
  svg.innerHTML = g;
}

// ---------- Trade Modal & Quick Actions ----------
function findDerivPos(sym) {
  const u = String(sym || "").toUpperCase();
  return (pstate.data?.derivatives?.positions || []).find((p) => String(p.symbol || "").toUpperCase() === u);
}

function findSpotPos(asset) {
  const u = String(asset || "").toUpperCase();
  const s = pstate.data?.spot || {};
  return [...(s.positions || []), ...(s.dust_positions || [])].find((p) => String(p.asset || "").toUpperCase() === u);
}

async function handleDerivQuick(sym, kind) {
  const p = findDerivPos(sym);
  if (!p) return;
  const h = p.health || {};
  if (kind === "take50" || kind === "reduce35") {
    const pct = kind === "take50" ? 50 : 35;
    await pstate.callbacks.onQuickExecute?.(
      "/api/trade/deriv/close",
      { symbol: p.symbol, side: p.side, size: p.size, portion_pct: pct, order_type: "mkt" },
      { label: `${kind === "take50" ? "Take 50% Profit" : "Reduce 35%"} ${p.display}`, onSuccess: () => refreshOrderLog() }
    );
    return;
  }
  let sl = null;
  let tp = null;
  let lbl = `Protect ${p.display}`;
  if (kind === "sl") {
    sl = h.recommended_stop;
    lbl = `Add SL ${p.display} (${fmtPx(sl)})`;
  } else if (kind === "sl_tp") {
    sl = p.stop_loss_price || h.recommended_stop;
    tp = p.take_profit_price || h.recommended_target;
    lbl = `Add SL/TP ${p.display}`;
  } else if (kind === "be") {
    sl = p.entry_price;
    lbl = `Move SL to Breakeven (${p.display})`;
  }
  await pstate.callbacks.onQuickExecute?.(
    "/api/trade/deriv/protect",
    {
      symbol: p.symbol,
      side: p.side,
      size: p.size,
      mark_price: p.mark_price,
      stop_loss: sl,
      take_profit: tp,
      portion_pct: 100,
      replace_existing: true,
      existing_orders: p.open_orders || [],
    },
    { label: lbl, onSuccess: () => refreshOrderLog() }
  );
}

function openDerivModal(sym, mode = "protect", extraDefaults = {}) {
  const p = findDerivPos(sym);
  if (!p) return;
  pstate.callbacks.onOpenTradeModal?.({
    venue: "derivatives",
    symbol: p.symbol,
    mode,
    side: p.side,
    defaults: extraDefaults,
    onExecuted: () => refreshOrderLog(),
  });
}

async function handleSpotQuick(asset, kind) {
  const p = findSpotPos(asset);
  if (!p) return;
  const eurusd = pstate.data?.combined?.eurusd || 1.08;
  const sp = p.analysis?.spot_plan;
  const assetClass = p.asset_type === "xstock" ? "tokenized_asset" : null;
  const pair = p.pair || `${p.xstock || p.asset}/USD`;
  if (kind === "trim30") {
    const qty = Number(((p.available_qty || p.qty || 0) * 0.30).toFixed(6));
    if (qty <= 0) return;
    await pstate.callbacks.onQuickExecute?.(
      "/api/trade/spot/order",
      { pair, asset_class: assetClass, side: "sell", order_type: "market", volume: qty, eurusd },
      { label: `Trim 30% ${p.display}`, onSuccess: () => refreshOrderLog() }
    );
    return;
  }
  if ((kind === "t2" || kind === "t2t3") && sp?.tranches?.length >= 2) {
    const list = kind === "t2" ? [sp.tranches[1]] : sp.tranches.slice(1, 3);
    await pstate.callbacks.onQuickExecute?.(
      "/api/trade/spot/order",
      { pair, asset_class: assetClass, side: "buy", order_type: "limit", tranches: list, eurusd },
      { label: `Stage ${kind === "t2" ? "T2" : "T2+T3"} Limit ${p.display}`, onSuccess: () => refreshOrderLog() }
    );
  }
}

function openSpotModal(asset, mode = "protect", extraDefaults = {}) {
  const p = findSpotPos(asset);
  if (!p) return;
  const sp = p.analysis?.spot_plan;
  pstate.callbacks.onOpenTradeModal?.({
    venue: "spot",
    symbol: p.asset,
    mode,
    defaults: mode === "open_spot" && sp ? { spot_eur: sp.alloc_eur, tranches: sp.tranches, ...extraDefaults } : extraDefaults,
    onExecuted: () => refreshOrderLog(),
  });
}

async function handleIdleAction(idx, mode) {
  const c = (pstate._auditIdle || [])[idx];
  if (!c) return;
  const sym = c.xstock || c.underlying;
  const eurusd = pstate.data?.combined?.eurusd || 1.08;
  const pair = c.xstock ? `${c.xstock}/USD` : `${c.underlying}/USD`;
  const assetClass = c.xstock ? "tokenized_asset" : null;
  if (mode === "modal") {
    pstate.callbacks.onOpenTradeModal?.({
      venue: "spot",
      symbol: sym,
      mode: "open_spot",
      defaults: { spot_eur: c.suggested_eur, take_profit: c.target },
      onExecuted: () => refreshOrderLog(),
    });
    return;
  }
  if (mode === "tranches") {
    const px1 = c.entry_now || 100;
    const tot = c.suggested_eur || 150;
    const tranches = [
      { label: "T1 Market/Now", eur: Math.round(tot * 0.4), price: Number(px1.toFixed(4)) },
      { label: "T2 Dip (-4%)", eur: Math.round(tot * 0.35), price: Number((px1 * 0.96).toFixed(4)) },
      { label: "T3 Deep (-8%)", eur: Math.round(tot * 0.25), price: Number((px1 * 0.92).toFixed(4)) },
    ];
    await pstate.callbacks.onQuickExecute?.(
      "/api/trade/spot/order",
      { pair, asset_class: assetClass, side: "buy", order_type: "limit", tranches, eurusd },
      { label: `Stage 3-Tranche ${c.underlying}`, onSuccess: () => refreshOrderLog() }
    );
    return;
  }
  const px = c.entry_now || 0;
  const eur = Math.round((c.suggested_eur || 150) * 0.4);
  const vol = px > 0 ? Number(((eur * eurusd) / px).toFixed(6)) : 0;
  if (!vol) return;
  await pstate.callbacks.onQuickExecute?.(
    "/api/trade/spot/order",
    { pair, asset_class: assetClass, side: "buy", order_type: "market", volume: vol, price: px, eurusd },
    { label: `Buy T1 ${c.underlying} (${fmtEur(eur, 0)})`, onSuccess: () => refreshOrderLog() }
  );
}

async function executeSwapAction(fromVenue, fromSym, toSym, toSide = "long", openModal = false) {
  const fromPos = fromVenue === "derivatives" ? findDerivPos(fromSym) : findSpotPos(fromSym);
  if (!fromPos) return;
  if (openModal) {
    pstate.callbacks.onOpenTradeModal?.({
      venue: fromVenue,
      symbol: toSym,
      mode: "swap",
      side: toSide,
      defaults: { swap_from: fromPos },
      onExecuted: () => refreshOrderLog(),
    });
    return;
  }
  try {
    const ctx = await api(`/api/trade/context/${encodeURIComponent(fromVenue)}/${encodeURIComponent(toSym)}?tf=${fromVenue === "derivatives" ? "4h" : "1d"}&bars=60`);
    const sp = ctx.spec || {};
    const an = ctx.analysis || {};
    const livePx = Number(ctx.ticker?.mark || ctx.ticker?.price || 0);
    const eurusd = pstate.data?.combined?.eurusd || 1.08;
    if (fromVenue === "derivatives") {
      const plan = (an.plans || {})[toSide] || an.recommended_plan || {};
      const mgn = plan.margin_eur || fromPos.margin_used_eur || 50;
      const lev = plan.leverage || fromPos.leverage || 3;
      const size = plan.qty || (livePx > 0 ? Number(((mgn * lev * eurusd) / livePx).toFixed(4)) : 0);
      await pstate.callbacks.onQuickExecute?.(
        "/api/trade/swap",
        {
          venue: "derivatives",
          close_spec: { symbol: fromPos.symbol, side: fromPos.side, size: fromPos.size, portion_pct: 100 },
          open_spec: {
            symbol: sp.symbol || toSym,
            side: toSide,
            size,
            order_type: "mkt",
            leverage: lev,
            stop_loss: plan.stop || null,
            take_profit: plan.target || null,
          },
        },
        { label: `Swap ${fromPos.display} → ${sp.display || toSym}`, onSuccess: () => refreshOrderLog() }
      );
    } else {
      const eur = fromPos.value_eur || an.spot_plan?.alloc_eur || 150;
      const vol = livePx > 0 ? Number(((eur * eurusd) / livePx).toFixed(6)) : 0;
      await pstate.callbacks.onQuickExecute?.(
        "/api/trade/swap",
        {
          venue: "spot",
          close_spec: { pair: fromPos.pair, asset_class: fromPos.asset_type === "xstock" ? "tokenized_asset" : null, volume: fromPos.available_qty || fromPos.qty },
          open_spec: { pair: sp.pair || `${toSym}/USD`, asset_class: sp.asset_class, order_type: "market", volume: vol, eurusd },
        },
        { label: `Swap ${fromPos.display} → ${sp.display || toSym}`, onSuccess: () => refreshOrderLog() }
      );
    }
  } catch (err) {
    pstate.keyErr = err.message;
    renderPortfolio();
  }
}

async function cancelKrakenOrder(venue, orderId, symbol) {
  await pstate.callbacks.onQuickExecute?.(
    "/api/trade/cancel",
    { venue, order_id: orderId, symbol },
    { label: `Cancel ${venue} order`, onSuccess: () => refreshOrderLog() }
  );
}

function bindHeroEvents(root) {
  $$("[data-pfmode]", root).forEach((b) =>
    b.addEventListener("click", () => {
      pstate.viewMode = b.dataset.pfmode;
      api("/api/settings", { method: "POST", body: JSON.stringify({ portfolio_view_mode: pstate.viewMode }) }).catch(() => {});
      renderPortfolio();
    })
  );
  $("#pfSyncBtn", root)?.addEventListener("click", syncPortfolioNow);
  $("#pfAnalyzeBtn", root)?.addEventListener("click", startPortfolioAnalysis);
  $("#pfSyncCapBtn", root)?.addEventListener("click", syncCapitalToSettings);
  $("#pfKeysBtn", root)?.addEventListener("click", () => {
    pstate.showKeysPanel = !pstate.showKeysPanel;
    renderPortfolio();
  });
  $("#pfToggleOrdersBtn", root)?.addEventListener("click", () => {
    pstate.showOrdersLog = !pstate.showOrdersLog;
    renderPortfolio();
  });
  $$("[data-pf-protect-all]", root).forEach((el) =>
    el.addEventListener("click", () =>
      pstate.callbacks.onQuickExecute?.(
        "/api/trade/deriv/protect-all-missing",
        {},
        { label: "Add All Missing Stop-Losses", onSuccess: () => refreshOrderLog() }
      )
    )
  );
  $$("[data-pf-open-sym]", root).forEach((el) =>
    el.addEventListener("click", () => {
      if (el.dataset.pfOpenVenue === "derivatives") openDerivModal(el.dataset.pfOpenSym, "protect");
      else openSpotModal(el.dataset.pfOpenSym, "protect");
    })
  );
  $$("[data-pf-qswap]", root).forEach((el) =>
    el.addEventListener("click", () => {
      const sw = (pstate._auditSwaps || [])[Number(el.dataset.pfQswap)];
      if (!sw) return;
      const rep = sw.replacement;
      const toSym = rep.mode === "perps" ? rep.symbol : (rep.xstock || rep.underlying || rep.symbol);
      executeSwapAction(sw.venue, sw.current_symbol, toSym, rep.side || "long", false);
    })
  );
  $$("[data-pf-mswap]", root).forEach((el) =>
    el.addEventListener("click", () => {
      const sw = (pstate._auditSwaps || [])[Number(el.dataset.pfMswap)];
      if (!sw) return;
      const rep = sw.replacement;
      const toSym = rep.mode === "perps" ? rep.symbol : (rep.xstock || rep.underlying || rep.symbol);
      executeSwapAction(sw.venue, sw.current_symbol, toSym, rep.side || "long", true);
    })
  );
  $$("[data-pf-qidle]", root).forEach((el) =>
    el.addEventListener("click", () => handleIdleAction(Number(el.dataset.pfQidle), "buy"))
  );
  $$("[data-pf-sidle]", root).forEach((el) =>
    el.addEventListener("click", () => handleIdleAction(Number(el.dataset.pfSidle), "tranches"))
  );
  $$("[data-pf-midle]", root).forEach((el) =>
    el.addEventListener("click", () => handleIdleAction(Number(el.dataset.pfMidle), "modal"))
  );
  $$("[data-pfjump-sym]", root).forEach((el) =>
    el.addEventListener("click", () => jumpToPortfolioPosition(el.dataset.pfjumpSym, el.dataset.pfjumpVenue))
  );
  $$("[data-inspect-crash]", root).forEach((el) =>
    el.addEventListener("click", () => pstate.callbacks.onInspectInCrash?.(el.dataset.inspectCrash, el.dataset.inspectMode || "spot"))
  );
  $$("[data-run-crash]", root).forEach((el) =>
    el.addEventListener("click", () => pstate.callbacks.onRunCrashScan?.(el.dataset.runCrash))
  );
}

// ---------- Public Exports ----------
export async function initPortfolio(callbacks = {}) {
  if (pstate.inited) return;
  pstate.inited = true;
  pstate.callbacks = { ...pstate.callbacks, ...callbacks };
  connectPortfolioSSE();
  await loadPortfolioStatus();
  await loadPortfolio();
  if (pstate.status?.credentials?.any_configured) {
    const age = pstate.data?.combined?.synced_at ? Date.now() / 1000 - pstate.data.combined.synced_at : 9e9;
    if (!pstate.data?.connected || age > 300) {
      await syncPortfolioNow();
    }
  }
}

export function onPortfolioViewShown() {
  if (!pstate.inited) {
    initPortfolio();
    return;
  }
  renderPortfolio();
}

export function onPortfolioSettingsUpdated(settings) {
  if (!settings) return;
  if (settings.portfolio_view_mode) pstate.viewMode = settings.portfolio_view_mode;
  if (settings.portfolio_hide_dust != null) pstate.spotFilter.hideDust = Boolean(settings.portfolio_hide_dust);
  renderPortfolio();
}

export async function onCrashScanCompleted() {
  if (!pstate.inited) return;
  if (pstate.status?.credentials?.any_configured) {
    await syncPortfolioNow();
  }
}

export function applyLivePortfolioData(pfData) {
  if (!pfData) return;
  pstate.data = pfData;
  refreshOrderLog().then(() => renderPortfolio());
  renderPortfolio();
}

export function getPortfolioState() {
  return pstate.data;
}

export function jumpToPortfolioPosition(symbol, venue) {
  const symU = String(symbol || "").toUpperCase();
  if (venue === "derivatives") {
    pstate.viewMode = "all";
    pstate.derivFilter = { kind: "all", q: "" };
    pstate.derivOpen.add(symU);
    renderPortfolio();
    requestAnimationFrame(() =>
      document.querySelector(`#pfDerivRows tr.row[data-dsym="${symU}"]`)?.scrollIntoView({ behavior: "smooth", block: "start" })
    );
  } else {
    pstate.viewMode = "all";
    pstate.spotFilter.kind = "all";
    pstate.spotFilter.q = "";
    pstate.spotOpen.add(symU);
    renderPortfolio();
    requestAnimationFrame(() =>
      document.querySelector(`#pfSpotRows tr.row[data-sasset="${symU}"]`)?.scrollIntoView({ behavior: "smooth", block: "start" })
    );
  }
}
