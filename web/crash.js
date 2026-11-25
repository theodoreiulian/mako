// Remora Perpetuals scan & research workbench shell (vanilla ES module, zero build step).
// The board, macro header, workbench and charts live in crash_perps.js.
import {
  drawPerpChart,
  mountPerpBoard,
  renderAllPerps,
  renderPerpMacroSection,
  renderPerpWorkbench,
  setPerpPortfolioLookup,
  updatePerpCatalogDatalist,
} from "/static/crash_perps.js";
import { initHelpSystem } from "/static/help.js";

const $ = (s, el = document) => el.querySelector(s);
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const PERP_STAGE_LABELS = {
  macro: "Macro & F&G",
  universe: "All perpetuals",
  candles: "1d / 4h / 1h bars",
  positioning: "Funding, OI & L/S",
  fundamentals: "Fin / CG / news",
  score: "7-pillar L/S size",
  ai: "AI synthesis",
  portfolio: "L/S book",
};

const cstate = {
  inited: false,
  running: false,
  status: null,
  stages: {},
  portfolio: null,
  handlers: {
    onScanDone: null,
    onOpenPortfolioPosition: null,
    onOpenTradeModal: null,
    onQuickExecute: null,
  },
  perps: {
    macro: null,
    scan: null,
    rows: [],
    catalog: [],
    filters: { tier: "recommended", cls: "any", group: null, q: "" },
    sort: { key: "rank", asc: true },
    open: new Set(),
    sideView: {},
    research: null,
    researchLoading: false,
    researchError: null,
    researchTab: "derivs",
    researchChartTf: "4h",
    compare: [],
    capitalEur: 200,
    riskProfile: "growth",
    maxPositions: 4,
    showMarketDetails: false,
  },
};

async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
}

// ---------- SSE & status ----------
function connectCrashSSE() {
  const es = new EventSource("/api/crash/events");
  es.onmessage = (m) => {
    const ev = JSON.parse(m.data);
    if (ev.type === "stage") {
      cstate.stages[ev.stage] = { ...(cstate.stages[ev.stage] || {}), ...ev };
      $("#crashRail").hidden = false;
      setCrashRunning(true);
      renderCrashRail();
    } else if (ev.type === "progress") {
      cstate.stages[ev.stage] = {
        ...(cstate.stages[ev.stage] || {}),
        done: ev.done,
        total: ev.total,
        status: "running",
      };
      renderCrashRail();
      if (ev.msg) crashRailLog(ev.msg);
    } else if (ev.type === "log") {
      crashRailLog(ev.msg, ev.level);
    } else if (ev.type === "done") {
      crashRailLog(`Perpetuals scan finished in ${ev.elapsed}s`);
      setCrashRunning(false);
      loadCrashLatest();
      loadCrashStatus();
      cstate.handlers.onScanDone?.();
      setTimeout(() => {
        if (!cstate.running) $("#crashRail").hidden = true;
      }, 4500);
    } else if (ev.type === "error") {
      crashRailLog(ev.msg, "warn");
      setCrashRunning(false);
    }
  };
}

function crashRailLog(msg, level) {
  const el = $("#crashRailLog");
  if (el) el.innerHTML = `<span class="${level === "warn" ? "warn" : ""}">${esc(msg)}</span>`;
}

function renderCrashRail() {
  const order = cstate.status?.stage_order || Object.keys(PERP_STAGE_LABELS);
  const el = $("#crashStages");
  if (!el) return;
  el.className = "stages stages-8";
  el.innerHTML = order
    .map((k) => {
      const s = cstate.stages[k] || { status: "pending", done: 0, total: 0 };
      const pct = s.status === "done" ? 100 : s.total ? Math.min(100, (s.done / s.total) * 100) : 0;
      const right = s.status === "skipped" ? "skipped" : s.total ? `${s.done}/${s.total}` : "";
      return `<li class="stage ${s.status}"><div class="t"><span>${PERP_STAGE_LABELS[k] || k}</span><span>${right}</span></div><div class="track"><i style="width:${pct}%"></i></div></li>`;
    })
    .join("");
}

function setCrashRunning(on) {
  cstate.running = on;
  const pb = $("#perpScanBtn");
  if (pb) {
    pb.classList.toggle("running", on);
    $(".scan-label", pb).textContent = on ? "Scanning perps… (cancel)" : "Scan all perpetuals";
  }
}

async function loadCrashStatus() {
  try {
    cstate.status = await api("/api/crash/status");
    const st = cstate.status.settings || {};
    cstate.perps.capitalEur = st.capital_eur || 200;
    cstate.perps.riskProfile = st.risk_profile || "growth";
    cstate.perps.maxPositions = st.max_positions || 4;
    setCrashRunning(cstate.status.running);
    if (cstate.status.running && cstate.status.stages) {
      cstate.stages = cstate.status.stages;
      $("#crashRail").hidden = false;
      renderCrashRail();
    }
  } catch {
    // ignore
  }
}

async function loadCrashLatest() {
  try {
    const { scan } = await api("/api/crash/latest");
    const ps = cstate.perps;
    ps.scan = scan;
    ps.rows = scan ? scan.results || [] : [];
    if (scan?.summary?.macro) ps.macro = scan.summary.macro;
    renderAllPerps(perpCtx());
  } catch {
    // ignore
  }
}

async function loadCrashMacro(refresh = false) {
  try {
    const { macro } = await api(`/api/crash/macro${refresh ? "?refresh=true" : ""}`);
    cstate.perps.macro = macro;
    renderPerpMacroSection(perpCtx());
  } catch {
    // ignore
  }
}

async function loadCrashCatalog() {
  try {
    const data = await api("/api/crash/catalog");
    cstate.perps.catalog = data.items || [];
    updatePerpCatalogDatalist(cstate.perps.catalog);
  } catch {
    // ignore
  }
}

async function runPerpResearch(rawSymbol, { refresh = false, ai = false } = {}) {
  const sym = String(rawSymbol || "").trim().toUpperCase();
  if (!sym) return;
  const ps = cstate.perps;
  ps.researchLoading = true;
  ps.researchError = null;
  renderPerpWorkbench(perpCtx());
  try {
    const q = new URLSearchParams();
    if (refresh) q.set("refresh", "true");
    if (ai) q.set("ai", "true");
    const { research } = await api(`/api/crash/research/${encodeURIComponent(sym)}?${q.toString()}`);
    ps.research = research;
    ps.researchLoading = false;
    renderPerpWorkbench(perpCtx());
    drawPerpChart(`pwbChart_${research.symbol}`, research, ps.researchChartTf, ps.sideView[research.symbol]);
  } catch (e) {
    ps.researchLoading = false;
    ps.researchError = e.message || "Perpetual contract lookup failed";
    renderPerpWorkbench(perpCtx());
  }
}

function perpCtx() {
  return {
    cstate,
    runPerpResearch,
    onOpenPortfolioPosition: (sym, venue) => cstate.handlers.onOpenPortfolioPosition?.(sym, venue),
    onOpenTradeModal: (spec) => cstate.handlers.onOpenTradeModal?.(spec),
    onQuickExecute: (ep, body, opts) => cstate.handlers.onQuickExecute?.(ep, body, opts),
    onRefreshMacro: (refresh) => loadCrashMacro(refresh),
    onCancelScan: async () => {
      await api("/api/crash/scan/cancel", { method: "POST" }).catch(() => {});
      setCrashRunning(false);
    },
    onStartPerpScan: async () => {
      cstate.stages = {};
      $("#crashRail").hidden = false;
      renderCrashRail();
      crashRailLog("Starting full Kraken Perpetuals analysis across all contracts…");
      try {
        await api("/api/crash/scan", {
          method: "POST",
          body: JSON.stringify({
            capital_eur: cstate.perps.capitalEur,
            risk_profile: cstate.perps.riskProfile,
          }),
        });
        setCrashRunning(true);
      } catch (e) {
        crashRailLog(e.message, "warn");
      }
    },
  };
}

function mountSkeleton() {
  $("#crashView").innerHTML = `
    <div class="pp-shell">
      <section class="crash-macro pp-card pp-top-card" id="crashMacro"><div class="pp-toolbar"><span class="muted">Loading live macro telemetry…</span></div></section>
      <section class="crash-portfolio" id="crashPortfolio"></section>
      <section class="crash-workbench pp-card pp-wb-card" id="crashWorkbench"></section>
      <section class="crash-compare pp-card pp-cmp-tray" id="crashCompare" hidden></section>
      <section class="board pp-card pp-board" id="crashBoard"></section>
      <footer class="foot" id="crashFoot"></footer>
    </div>
  `;
  mountPerpBoard(perpCtx());
  renderAllPerps(perpCtx());
}

function redrawCharts() {
  const ps = cstate.perps;
  if (ps.research) {
    requestAnimationFrame(() => drawPerpChart(`pwbChart_${ps.research.symbol}`, ps.research, ps.researchChartTf, ps.sideView[ps.research.symbol]));
  }
  ps.rows.filter((r) => ps.open.has(r.symbol)).forEach((r) => {
    requestAnimationFrame(() => drawPerpChart(`prowChart_${r.symbol}`, r, "4h", ps.sideView[r.symbol]));
  });
}

// ---------- Public init & lifecycle ----------
export async function initCrash() {
  if (cstate.inited) return;
  cstate.inited = true;
  initHelpSystem();
  mountSkeleton();
  connectCrashSSE();
  await loadCrashStatus();
  await Promise.all([loadCrashLatest(), loadCrashCatalog()]);
  if (!cstate.perps.macro) await loadCrashMacro(false);
  else renderPerpMacroSection(perpCtx());
  window.addEventListener("resize", redrawCharts);
}

export function onCrashSettingsUpdated(settings) {
  if (!settings) return;
  cstate.perps.capitalEur = settings.capital_eur || cstate.perps.capitalEur;
  cstate.perps.riskProfile = settings.risk_profile || cstate.perps.riskProfile;
  cstate.perps.maxPositions = settings.max_positions || cstate.perps.maxPositions;
  if (cstate.inited) renderPerpMacroSection(perpCtx());
}

export function setPortfolioData(pfData) {
  cstate.portfolio = pfData;
  setPerpPortfolioLookup(pfData?.lookup?.deriv_by_symbol || {});
  if (cstate.inited) renderAllPerps(perpCtx());
}

export function setCrashHandlers(handlers = {}) {
  cstate.handlers = { ...cstate.handlers, ...handlers };
}

export async function openCrashResearch(symbol) {
  if (!cstate.inited) await initCrash();
  const inp = $("#pwbInput");
  if (inp) inp.value = symbol;
  await runPerpResearch(symbol);
  $("#crashWorkbench")?.scrollIntoView({ behavior: "smooth", block: "start" });
}

export async function triggerCrashScanFromExternal() {
  if (!cstate.inited) await initCrash();
  if (cstate.running) return;
  await perpCtx().onStartPerpScan();
}

export function onCrashViewShown() {
  if (!cstate.inited) {
    initCrash();
    return;
  }
  redrawCharts();
}
