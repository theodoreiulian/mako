// Remora Crash Dips & Spot xStocks / Perpetuals Research Workbench (vanilla ES module, zero build step).
import { icon } from "/static/icons.js";
import {
  drawPerpChart,
  mountPerpBoard,
  renderAllPerps,
  renderPerpMacroSection,
  renderPerpWorkbench,
  setPerpPortfolioLookup,
  updatePerpCatalogDatalist,
} from "/static/crash_perps.js";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const CRASH_STAGE_LABELS = {
  macro: "Macro & sectors",
  universe: "Kraken xStocks",
  prices: "1Y prices",
  fundamentals: "4Y financials & news",
  score: "6-pillar score",
  ai: "AI synthesis",
  portfolio: "3-tranche plans",
};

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

const TIER_META = {
  strong_buy: { label: "Strong Buy", cls: "sb" },
  accumulate: { label: "Accumulate", cls: "acc" },
  speculative: { label: "Speculative", cls: "spec" },
  defensive: { label: "Defensive", cls: "def" },
  avoid: { label: "Avoid", cls: "avd" },
};

const TRAD_META = {
  online_24_7: { label: "24/7 Spot", cls: "t24" },
  spot_market_hours: { label: "Spot Book", cls: "tbook" },
  convert_only: { label: "Convert", cls: "tconv" },
  not_on_kraken: { label: "Not on Kraken", cls: "tno" },
};

const QUICK_TICKERS = ["NVDA", "TSM", "MSFT", "AVGO", "GOOGL", "META", "PLTR", "WMT", "SMH", "ANTx"];

const cstate = {
  inited: false,
  mode: "spot", // "spot" | "perps"
  running: false,
  runningMode: null,
  status: null,
  macro: null,
  scan: null,
  rows: [],
  catalog: [],
  stages: {},
  filters: { tier: "actionable", trad: "any", sector: null, q: "" },
  sort: { key: "rank", asc: true },
  open: new Set(),
  research: null,
  researchLoading: false,
  researchError: null,
  researchTab: "financials",
  researchRange: "6M",
  compare: [],
  scope: "core",
  capitalEur: 1000,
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
const fmtPct = (x, d = 1, sign = false) =>
  x == null || isNaN(x) ? "–" : `${sign && x > 0 ? "+" : ""}${Number(x).toFixed(d)}%`;
const fmtEur = (x, d = 0) =>
  x == null || isNaN(x) ? "–" : `${x < 0 ? "−" : ""}${Math.abs(x).toFixed(d)} €`;
const fmtSignedEur = (x, d = 2) =>
  x == null || isNaN(x) ? "–" : `${x > 0 ? "+" : x < 0 ? "−" : ""}${Math.abs(x).toFixed(d)} €`;
function fmtBigUsd(x) {
  if (x == null || isNaN(x)) return "–";
  const s = x < 0 ? "−$" : "$";
  const a = Math.abs(x);
  if (a >= 1e12) return `${s}${(a / 1e12).toFixed(2)}T`;
  if (a >= 1e9) return `${s}${(a / 1e9).toFixed(1)}B`;
  if (a >= 1e6) return `${s}${(a / 1e6).toFixed(1)}M`;
  if (a >= 1e3) return `${s}${(a / 1e3).toFixed(0)}k`;
  return `${s}${a.toFixed(0)}`;
}
const cls = (x) => (x > 0 ? "up" : x < 0 ? "down" : "");
function ago(ts) {
  if (!ts) return "";
  const h = (Date.now() / 1000 - ts) / 3600;
  if (h < 1) return `${Math.max(1, Math.round(h * 60))}m`;
  if (h < 48) return `${Math.round(h)}h`;
  return `${Math.round(h / 24)}d`;
}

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
    const evMode = ev.mode || cstate.runningMode || cstate.mode || "spot";
    if (ev.type === "stage") {
      cstate.runningMode = evMode;
      cstate.stages[ev.stage] = { ...(cstate.stages[ev.stage] || {}), ...ev };
      $("#crashRail").hidden = false;
      setCrashRunning(true, evMode);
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
      crashRailLog(`${evMode === "perps" ? "Perpetuals" : "Crash dip"} scan finished in ${ev.elapsed}s`);
      setCrashRunning(false);
      loadCrashLatest(evMode);
      loadCrashStatus();
      cstate.handlers.onScanDone?.(evMode);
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
  const activeMode = cstate.runningMode || cstate.mode;
  const isPerps = activeMode === "perps";
  const order = isPerps
    ? cstate.status?.perp_stage_order || Object.keys(PERP_STAGE_LABELS)
    : cstate.status?.spot_stage_order || Object.keys(CRASH_STAGE_LABELS);
  const labels = isPerps ? PERP_STAGE_LABELS : CRASH_STAGE_LABELS;
  const el = $("#crashStages");
  if (!el) return;
  el.className = `stages ${isPerps ? "stages-8" : "stages-7"}`;
  el.innerHTML = order
    .map((k) => {
      const s = cstate.stages[k] || { status: "pending", done: 0, total: 0 };
      const pct = s.status === "done" ? 100 : s.total ? Math.min(100, (s.done / s.total) * 100) : 0;
      const right = s.status === "skipped" ? "skipped" : s.total ? `${s.done}/${s.total}` : "";
      return `<li class="stage ${s.status}"><div class="t"><span>${labels[k] || k}</span><span>${right}</span></div><div class="track"><i style="width:${pct}%"></i></div></li>`;
    })
    .join("");
}

function setCrashRunning(on, mode = null) {
  cstate.running = on;
  cstate.runningMode = on ? (mode || cstate.runningMode || cstate.mode) : null;
  const b = $("#crashScanBtn");
  if (b) {
    b.classList.toggle("running", on);
    $(".scan-label", b).textContent = on ? "Scanning dips… (cancel)" : "Scan crash dips";
  }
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
    cstate.scope = st.crash_scan_scope || "core";
    cstate.capitalEur = st.spot_capital_eur || 1000;
    cstate.perps.capitalEur = st.capital_eur || 200;
    cstate.perps.riskProfile = st.risk_profile || "growth";
    cstate.perps.maxPositions = st.max_positions || 4;
    if (st.crash_mode === "spot" || st.crash_mode === "perps") {
      cstate.mode = st.crash_mode;
    }
    setCrashRunning(cstate.status.running, cstate.status.running_mode);
    if (cstate.status.running && cstate.status.stages) {
      cstate.stages = cstate.status.stages;
      $("#crashRail").hidden = false;
      renderCrashRail();
    }
  } catch {
    // ignore
  }
}

async function loadCrashLatest(mode = cstate.mode) {
  try {
    const { scan } = await api(`/api/crash/latest?mode=${encodeURIComponent(mode)}`);
    if (mode === "perps") {
      cstate.perps.scan = scan;
      cstate.perps.rows = scan ? scan.results || [] : [];
      if (scan?.summary?.macro) cstate.perps.macro = scan.summary.macro;
      if (cstate.mode === "perps") renderActiveCrashView();
    } else {
      cstate.scan = scan;
      cstate.rows = scan ? scan.results || [] : [];
      if (scan?.summary?.macro) cstate.macro = scan.summary.macro;
      if (cstate.mode === "spot") renderActiveCrashView();
    }
  } catch {
    // ignore
  }
}

async function loadCrashMacro(refresh = false, mode = cstate.mode) {
  try {
    const q = new URLSearchParams({ mode });
    if (refresh) q.set("refresh", "true");
    const { macro } = await api(`/api/crash/macro?${q.toString()}`);
    if (mode === "perps") {
      cstate.perps.macro = macro;
      if (cstate.mode === "perps") renderPerpMacroSection(perpCtx());
    } else {
      cstate.macro = macro;
      if (cstate.mode === "spot") renderMacroSection();
    }
  } catch {
    // ignore
  }
}

async function loadCrashCatalog(mode = cstate.mode) {
  try {
    const data = await api(`/api/crash/catalog?mode=${encodeURIComponent(mode)}`);
    if (mode === "perps") {
      cstate.perps.catalog = data.items || [];
      updatePerpCatalogDatalist(cstate.perps.catalog);
    } else {
      cstate.catalog = data.items || [];
      updateCatalogDatalist();
    }
  } catch {
    // ignore
  }
}

function renderModeSwitchHtml() {
  return `<div class="mode-switch" role="group" aria-label="Trading mode">
    <button type="button" data-cmode="spot" class="${cstate.mode === "spot" ? "on" : ""}">Spot xStocks (0x)</button>
    <button type="button" data-cmode="perps" class="${cstate.mode === "perps" ? "on" : ""}">Perpetual Contracts (All Kraken)</button>
  </div>`;
}

async function switchCrashMode(nextMode) {
  if (nextMode !== "spot" && nextMode !== "perps") return;
  if (cstate.mode === nextMode) return;
  cstate.mode = nextMode;
  try {
    localStorage.setItem("remora_crash_mode", nextMode);
  } catch {
    // ignore
  }
  api("/api/settings", { method: "POST", body: JSON.stringify({ crash_mode: nextMode }) }).catch(() => {});
  mountActiveBoard();
  renderActiveCrashView();
  if (nextMode === "perps") {
    const tasks = [];
    if (!cstate.perps.scan) tasks.push(loadCrashLatest("perps"));
    if (!cstate.perps.macro) tasks.push(loadCrashMacro(false, "perps"));
    if (!cstate.perps.catalog.length) tasks.push(loadCrashCatalog("perps"));
    if (tasks.length) await Promise.all(tasks);
  } else {
    const tasks = [];
    if (!cstate.scan) tasks.push(loadCrashLatest("spot"));
    if (!cstate.macro) tasks.push(loadCrashMacro(false, "spot"));
    if (!cstate.catalog.length) tasks.push(loadCrashCatalog("spot"));
    if (tasks.length) await Promise.all(tasks);
  }
}

function bindCommonModeSwitch() {
  $$("[data-cmode]").forEach((b) =>
    b.addEventListener("click", () => {
      switchCrashMode(b.dataset.cmode);
    })
  );
}

async function runPerpResearch(rawSymbol, { refresh = false, ai = false } = {}) {
  const sym = String(rawSymbol || "").trim().toUpperCase();
  if (!sym) return;
  const ps = cstate.perps;
  ps.researchLoading = true;
  ps.researchError = null;
  renderPerpWorkbench(perpCtx());
  try {
    const q = new URLSearchParams({ mode: "perps" });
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
    renderModeSwitchHtml,
    bindCommonModeSwitch,
    runPerpResearch,
    onOpenPortfolioPosition: (sym, venue) => cstate.handlers.onOpenPortfolioPosition?.(sym, venue),
    onOpenTradeModal: (spec) => cstate.handlers.onOpenTradeModal?.(spec),
    onQuickExecute: (ep, body, opts) => cstate.handlers.onQuickExecute?.(ep, body, opts),
    onRefreshMacro: (refresh) => loadCrashMacro(refresh, "perps"),
    onCancelScan: async () => {
      await api("/api/crash/scan/cancel", { method: "POST" }).catch(() => {});
      setCrashRunning(false);
    },
    onStartPerpScan: async () => {
      cstate.stages = {};
      cstate.runningMode = "perps";
      $("#crashRail").hidden = false;
      renderCrashRail();
      crashRailLog("Starting full Kraken Perpetuals crash analysis across all ~196 contracts…");
      try {
        await api("/api/crash/scan", {
          method: "POST",
          body: JSON.stringify({
            mode: "perps",
            capital_eur: cstate.perps.capitalEur,
            risk_profile: cstate.perps.riskProfile,
          }),
        });
        setCrashRunning(true, "perps");
      } catch (e) {
        crashRailLog(e.message, "warn");
      }
    },
  };
}

function spotHeldFor(underlying) {
  if (!underlying) return null;
  const map = cstate.portfolio?.lookup?.spot_by_underlying || {};
  return map[String(underlying).toUpperCase()] || null;
}

// ---------- skeleton & rendering ----------
function mountSpotBoard() {
  const board = $("#crashBoard");
  if (!board) return;
  board.innerHTML = `
      <div class="filters" id="crashFilters">
        <div class="chips" data-cfilter="tier">
          <button data-v="actionable" class="on">Actionable</button>
          <button data-v="strong_buy">Strong Buy</button>
          <button data-v="accumulate">Accumulate</button>
          <button data-v="speculative">Speculative</button>
          <button data-v="defensive">Defensive</button>
          <button data-v="avoid">Avoid</button>
          <button data-v="holdings">My Holdings</button>
          <button data-v="all">All</button>
        </div>
        <div class="chips" data-cfilter="trad">
          <button data-v="any" class="on">All xStocks</button>
          <button data-v="online_24_7">24/7 Live</button>
          <button data-v="spot_book">Spot Book</button>
        </div>
        <span class="sector-pill" id="crashSectorPill" hidden></span>
        <input type="search" id="crashTableSearch" placeholder="Filter scanned tickers…" autocomplete="off" />
        <div class="count" id="crashCount"></div>
      </div>
      <div class="table-wrap">
        <table class="grid crash-grid" id="crashGrid">
          <thead>
            <tr>
              <th data-csort="rank" class="num">#</th>
              <th data-csort="underlying">Ticker · Kraken xStock</th>
              <th data-csort="tier">Verdict</th>
              <th data-csort="score" class="num">Dip Score</th>
              <th data-csort="r1w" class="num">1w Crash</th>
              <th data-csort="dd52" class="num">From 52w High</th>
              <th data-csort="rsi" class="num">RSI 14</th>
              <th data-csort="quality" class="num">Quality</th>
              <th data-csort="upside" class="num" title="Upside to Wall Street consensus target">Street Upside</th>
              <th data-csort="bounce" class="num" title="Shrunk empirical 20d post-dip bounce win rate">Bounce 20d</th>
              <th class="num" title="Tranche 1 immediate/open entry price">T1 Entry</th>
              <th class="num" title="30-90 day medium-term spot recovery target">Target</th>
              <th data-csort="ev" class="num" title="Expected spot return after Kraken fees & spread">Spot EV</th>
              <th class="num">Actions</th>
            </tr>
          </thead>
          <tbody id="crashRows"></tbody>
        </table>
        <div class="empty" id="crashEmpty" hidden></div>
      </div>
  `;
  bindBoardEvents();
}

function mountActiveBoard() {
  if (cstate.mode === "perps") {
    mountPerpBoard(perpCtx());
  } else {
    mountSpotBoard();
  }
}

function mountSkeleton() {
  const root = $("#crashView");
  root.innerHTML = `
    <section class="crash-macro" id="crashMacro"><p class="muted">Loading live crash macro telemetry…</p></section>
    <section class="crash-workbench" id="crashWorkbench"></section>
    <section class="crash-compare" id="crashCompare" hidden></section>
    <section class="crash-portfolio" id="crashPortfolio"></section>
    <section class="board" id="crashBoard"></section>
    <footer class="foot" id="crashFoot"></footer>
  `;
  mountActiveBoard();
  renderActiveCrashView();
}

function renderAllCrash() {
  renderMacroSection();
  renderWorkbench();
  renderCompareTray();
  const pf = $("#crashPortfolio");
  if (pf) pf.innerHTML = "";
  renderCrashTable();
  renderCrashFoot();
}

function renderActiveCrashView() {
  if (cstate.mode === "perps") {
    renderAllPerps(perpCtx());
  } else {
    renderAllCrash();
  }
}

// ---------- Macro & 11-Sector Heatmap ----------
function renderMacroSection() {
  const el = $("#crashMacro");
  if (!el) return;
  const m = cstate.macro;
  const sm = cstate.scan?.summary;
  const counts = sm?.counts || {};
  const cov = sm?.coverage || {};

  if (!m) {
    el.innerHTML = `<div class="crash-top"><div class="ctx-lead"><div class="phase-row">${renderModeSwitchHtml()}<span class="spot-badge">Spot xStocks · 0x Leverage</span></div><h1>Crash Dips &amp; Spot xStocks</h1><p>Loading S&amp;P 500, Nasdaq, SOX, Cboe VIX, US Treasury curve, and 11 S&amp;P sectors…</p></div>${renderScanControls()}</div>`;
    bindCommonModeSwitch();
    bindMacroControls();
    return;
  }

  const d = m.diagnosis || {};
  const bm = m.benchmarks || {};
  const idx = m.indices || {};
  const vix = m.vix || {};
  const tr = m.treasury || {};
  const cr = m.credit || {};
  const spy = bm.SPY || {};
  const qqq = bm.QQQ || {};
  const smh = bm.SMH || {};
  const gld = bm.GLD || {};
  const sox = idx.SOX || {};
  const sev = d.severity_score ?? 50;
  const sevCls = sev >= 70 ? "down" : sev >= 45 ? "warn-t" : "up";

  const scanSub = sm
    ? `Last scan: <b>${counts.strong_buy || 0} Strong Buy</b> · <b>${counts.accumulate || 0} Accumulate</b> · ${counts.speculative || 0} Speculative across ${cov.scanned}/${cov.kraken_spot_pairs} Kraken Spot xStocks (${sm.duration_s}s).`
    : `Spot-only (zero leverage) Kraken xStocks dip scanner + on-demand research for any US stock or ETF.`;

  const sectorsHtml = (m.sectors || [])
    .map((s) => {
      const r1w = s.ret_1w ?? 0;
      const bg =
        r1w <= -8
          ? "hm-deep"
          : r1w <= -4
            ? "hm-red"
            : r1w < 0
              ? "hm-soft"
              : "hm-up";
      const active = cstate.filters.sector === s.symbol ? "active" : "";
      return `<button class="hm-tile ${bg} ${active}" data-sec="${esc(s.symbol)}" title="${esc(s.label)} (${esc(s.symbol)}): ${esc(s.role)} · Click to filter scanner">
        <div class="hm-top"><b>${esc(s.symbol)}</b><span class="${cls(r1w)}">${fmtPct(r1w, 1, true)}</span></div>
        <div class="hm-name">${esc(s.label)}</div>
        <div class="hm-sub">1d ${fmtPct(s.ret_1d, 1, true)} · DD ${fmtPct(s.dd_from_peak, 1)}</div>
        <div class="hm-role">${esc(s.role)}</div>
      </button>`;
    })
    .join("");

  const driversHtml = (d.drivers || [])
    .map(
      (dr) => `<div class="drv-card sev-${esc(dr.severity)}">
        <div class="drv-head"><b>${esc(dr.title)}</b><span class="drv-sev">${esc(dr.severity)}</span></div>
        <p>${esc(dr.impact)}</p>
      </div>`
    )
    .join("");

  const eventsHtml = (m.macro_events || [])
    .slice(0, 6)
    .map(
      (e) =>
        `<li><b>${esc(e.title)}</b> <span class="muted">${esc(e.country)} · ${e.hours_from_now < 0 ? "released" : `in ${Math.round(e.hours_from_now)}h`}</span></li>`
    )
    .join("");

  el.innerHTML = `
    <div class="crash-top">
      <div class="ctx-lead">
        <div class="phase-row">
          ${renderModeSwitchHtml()}
          <span class="sev-pill ${sevCls}">Crash Severity ${sev}/100</span>
          <span class="phase-tag">${esc(d.phase || "Live Regime")}</span>
          <span class="spot-badge">Spot xStocks · 0x Leverage</span>
        </div>
        <h1>${esc(d.stance || "Staggered Spot Dip Selection")}</h1>
        <p>${scanSub} <span class="muted">Credit: ${esc(d.credit_verdict || "")}</span></p>
      </div>
      ${renderScanControls()}
    </div>

    <div class="ctx-figs crash-figs">
      <div class="fig"><div class="k">S&amp;P 500 (SPY)</div><div class="v">${fmtPx(spy.price)}</div><div class="s"><span class="${cls(spy.ret_1w)}">${fmtPct(spy.ret_1w, 1, true)}</span> 1w · <span class="down">${fmtPct(spy.dd_from_peak, 1)}</span> off high</div></div>
      <div class="fig"><div class="k">Nasdaq 100 (QQQ)</div><div class="v">${fmtPx(qqq.price)}</div><div class="s"><span class="${cls(qqq.ret_1w)}">${fmtPct(qqq.ret_1w, 1, true)}</span> 1w · <span class="down">${fmtPct(qqq.dd_from_peak, 1)}</span> off high</div></div>
      <div class="fig"><div class="k">Semis (SMH${sox.last ? " · SOX" : ""})</div><div class="v">${fmtPx(smh.price)}</div><div class="s"><span class="${cls(smh.ret_1w)}">${fmtPct(smh.ret_1w, 1, true)}</span> 1w · <span class="down">${fmtPct(smh.dd_from_peak, 1)}</span> DD${sox.pct ? ` · SOX ${esc(sox.pct)}` : ""}</div></div>
      <div class="fig"><div class="k">Cboe VIX</div><div class="v ${vix.close >= 30 ? "down" : vix.close >= 22 ? "warn-t" : "up"}">${fmtNum(vix.close, 2)}</div><div class="s">High ${fmtNum(vix.high, 2)} · 5d ${fmtPct(vix.chg_5d_pct, 1, true)}</div></div>
      <div class="fig"><div class="k">US 10Y Yield</div><div class="v ${tr.y10 >= 4.8 ? "down" : ""}">${tr.y10 != null ? tr.y10.toFixed(2) + "%" : "–"}</div><div class="s">2Y ${tr.y2 != null ? tr.y2.toFixed(2) + "%" : "–"} · 30Y ${tr.y30 != null ? tr.y30.toFixed(2) + "%" : "–"} · 2s10s ${tr.spread_2s10s_bps != null ? (tr.spread_2s10s_bps >= 0 ? "+" : "") + tr.spread_2s10s_bps + "bp" : "–"}</div></div>
      <div class="fig"><div class="k">Credit (HYG/TLT)</div><div class="v ${cls(cr.hyg_vs_tlt_1w_pct)}">${fmtPct(cr.hyg_vs_tlt_1w_pct, 2, true)}</div><div class="s">HYG 1w ${fmtPct(cr.hyg_1w, 1, true)} · DD ${fmtPct(cr.hyg_dd, 1)}</div></div>
      <div class="fig"><div class="k">Gold (GLD)</div><div class="v">${fmtPx(gld.price)}</div><div class="s"><span class="${cls(gld.ret_1w)}">${fmtPct(gld.ret_1w, 1, true)}</span> 1w · 1d ${fmtPct(gld.ret_1d, 1, true)}</div></div>
    </div>

    <div class="hm-wrap">
      <div class="hm-head">
        <span>11 S&amp;P Sectors · Crash Week Dispersion (${esc(d.sectors_down_1w || "")} red)</span>
        <span class="muted">Click any sector to filter the dip table below</span>
      </div>
      <div class="hm-grid">${sectorsHtml}</div>
    </div>

    <details class="crash-drivers">
      <summary>November 2026 Crash Drivers, CTA Overhang &amp; Macro Calendar (${(d.drivers || []).length} active drivers)</summary>
      <div class="drv-grid">${driversHtml}</div>
      ${eventsHtml ? `<div class="drv-cal"><b>Upcoming macro calendar:</b> <ul>${eventsHtml}</ul></div>` : ""}
    </details>
  `;
  bindCommonModeSwitch();
  bindMacroControls();
}

function renderScanControls() {
  const spotCap = cstate.portfolio?.spot?.connected ? cstate.portfolio.spot.summary?.total_value_eur : null;
  return `<div class="crash-ctrl">
    <div class="chips" id="crashScopeChips" title="Core scans ~85 major liquid stocks & ETFs; All scans all 178 Kraken Spot xStocks">
      <button data-scope="core" class="${cstate.scope === "core" ? "on" : ""}">Core (~85)</button>
      <button data-scope="all" class="${cstate.scope === "all" ? "on" : ""}">All (178)</button>
    </div>
    <label class="cap-in" title="Spot capital in EUR to allocate across 3-tranche xStocks orders">
      <span>Spot €</span>
      <input type="number" id="crashCapInput" value="${esc(cstate.capitalEur)}" min="100" step="100" />
    </label>
    ${spotCap && spotCap >= 25 ? `<button type="button" class="mini-btn" id="crashUseKrakenCap" data-kcap="${spotCap}" title="Fill Spot budget from live Kraken Spot balance">Kraken ${fmtEur(spotCap, 0)}</button>` : ""}
    <button class="ghost" id="crashRefreshMacro" title="Refresh live macro & sector telemetry">${icon("refresh")}Macro</button>
    <button class="scan ${cstate.running ? "running" : ""}" id="crashScanBtn"><span class="scan-label">${cstate.running ? "Scanning dips… (cancel)" : "Scan crash dips"}</span></button>
  </div>`;
}

function bindMacroControls() {
  $$("#crashScopeChips button").forEach((b) =>
    b.addEventListener("click", () => {
      cstate.scope = b.dataset.scope;
      $$("#crashScopeChips button").forEach((x) => x.classList.toggle("on", x === b));
    })
  );
  const capIn = $("#crashCapInput");
  if (capIn) {
    capIn.addEventListener("change", () => {
      const v = parseFloat(capIn.value);
      if (v >= 50) cstate.capitalEur = v;
    });
  }
  $("#crashUseKrakenCap")?.addEventListener("click", (e) => {
    const v = Math.round(parseFloat(e.currentTarget.dataset.kcap));
    if (v >= 25) {
      cstate.capitalEur = v;
      if (capIn) capIn.value = String(v);
    }
  });
  const ref = $("#crashRefreshMacro");
  if (ref) {
    ref.addEventListener("click", async () => {
      ref.textContent = "Refreshing…";
      await loadCrashMacro(true);
    });
  }
  const sb = $("#crashScanBtn");
  if (sb) {
    sb.addEventListener("click", async () => {
      if (cstate.running) {
        await api("/api/crash/scan/cancel", { method: "POST" }).catch(() => {});
        setCrashRunning(false);
        return;
      }
      cstate.stages = {};
      cstate.runningMode = "spot";
      $("#crashRail").hidden = false;
      renderCrashRail();
      crashRailLog("Starting top-down crash dip scan…");
      try {
        await api("/api/crash/scan", {
          method: "POST",
          body: JSON.stringify({ mode: "spot", scope: cstate.scope, spot_capital_eur: cstate.capitalEur }),
        });
        setCrashRunning(true, "spot");
      } catch (e) {
        crashRailLog(e.message, "warn");
      }
    });
  }
  $$(".hm-tile").forEach((t) =>
    t.addEventListener("click", () => {
      const sec = t.dataset.sec;
      cstate.filters.sector = cstate.filters.sector === sec ? null : sec;
      renderMacroSection();
      renderCrashTable();
      $("#crashBoard")?.scrollIntoView({ behavior: "smooth", block: "start" });
    })
  );
}

// ---------- On-Demand ANY-Ticker Research Workbench ----------
function updateCatalogDatalist() {
  const dl = $("#crashCatalogList");
  if (!dl) return;
  dl.innerHTML = cstate.catalog
    .slice(0, 600)
    .map((c) => `<option value="${esc(c.underlying)}">${esc(c.base)} · ${esc(TRAD_META[c.tradability]?.label || c.tradability)}</option>`)
    .join("");
}

async function runTickerResearch(rawTicker, { refresh = false, ai = false } = {}) {
  const sym = String(rawTicker || "").trim().toUpperCase();
  if (!sym) return;
  cstate.researchLoading = true;
  cstate.researchError = null;
  renderWorkbench();
  try {
    const q = new URLSearchParams();
    if (refresh) q.set("refresh", "true");
    if (ai) q.set("ai", "true");
    const qs = q.toString() ? `?${q.toString()}` : "";
    const { research } = await api(`/api/crash/research/${encodeURIComponent(sym)}${qs}`);
    cstate.research = research;
    cstate.researchLoading = false;
    renderWorkbench();
    drawDailyChart(`wbChart_${research.underlying}`, research, cstate.researchRange);
  } catch (e) {
    cstate.researchLoading = false;
    cstate.researchError = e.message || "Research lookup failed";
    renderWorkbench();
  }
}

function renderWorkbench() {
  const el = $("#crashWorkbench");
  if (!el) return;
  const r = cstate.research;
  const quickBtns = QUICK_TICKERS.map(
    (t) => `<button type="button" class="wb-quick" data-qsym="${esc(t)}">${esc(t)}</button>`
  ).join("");

  let bodyHtml = "";
  if (cstate.researchLoading) {
    bodyHtml = `<div class="wb-loading">Pulling 1Y price history, 4Y financial statements, analyst consensus targets, short interest, insider trades, Kraken xStock live quote, and 7-day news…</div>`;
  } else if (cstate.researchError) {
    bodyHtml = `<div class="wb-err">${esc(cstate.researchError)}</div>`;
  } else if (r) {
    bodyHtml = renderDossierHtml(r);
  }

  el.innerHTML = `
    <div class="wb-bar">
      <div class="wb-title">
        <h2>Ticker Research Workbench</h2>
        <span class="muted">Look up <b>any US stock, ETF, or Kraken xStock</b> — full 4Y financials, analyst targets, crash bounce stats, Kraken spot availability &amp; 3-tranche DCA plan.</span>
      </div>
      <form class="wb-form" id="wbForm">
        <input type="text" id="wbInput" list="crashCatalogList" placeholder="Enter any ticker (NVDA, TSM, MSFT, INTU, COST, ANTx…)" value="${esc(r?.underlying || "")}" autocomplete="off" />
        <datalist id="crashCatalogList"></datalist>
        <button type="submit" class="wb-go">Research</button>
      </form>
      <div class="wb-quicks"><span class="muted">Quick study:</span> ${quickBtns}</div>
    </div>
    ${bodyHtml}
  `;
  updateCatalogDatalist();

  $("#wbForm").addEventListener("submit", (e) => {
    e.preventDefault();
    runTickerResearch($("#wbInput").value);
  });
  $$(".wb-quick", el).forEach((b) =>
    b.addEventListener("click", () => {
      $("#wbInput").value = b.dataset.qsym;
      runTickerResearch(b.dataset.qsym);
    })
  );
  if (r && !cstate.researchLoading) {
    hydrateWorkbenchDossier(r);
  }
}

function renderDossierHtml(r) {
  const t = r.tech || {};
  const s = r.summary || {};
  const f = r.financials || {};
  const vm = r.valuation_metrics || {};
  const p = r.spot_plan;
  const bt = r.dip_backtest || {};
  const cat = r.catalysts || {};
  const nar = r.narrative || {};
  const inst = r.inst || {};
  const tm = TIER_META[r.tier] || { label: r.tier, cls: "avd" };
  const trm = TRAD_META[inst.tradability] || { label: inst.tradability, cls: "tno" };
  const hasGemini = Boolean(cstate.status?.keys?.gemini);
  const inCmp = cstate.compare.some((x) => x.underlying === r.underlying);

  const basis = r.weekend_basis_pct;
  const basisBadge =
    basis != null
      ? `<span class="basis-badge ${basis >= 1.5 ? "warn-b" : basis <= -0.3 ? "up-b" : ""}" title="Kraken live xStock mark vs underlying US Friday close">Kraken Basis ${fmtPct(basis, 2, true)}</span>`
      : "";

  const held = spotHeldFor(r.underlying);
  const heldBanner = held
    ? `<div class="my-pos-banner">
        <div>
          <b>Your Kraken Spot Position</b> · ${held.qty} ${esc(held.xstock || held.asset)} · Value <b>${fmtEur(held.value_eur, 2)}</b> (${held.weight_pct}% of Spot)
          · Avg Entry ${held.avg_entry_usd ? fmtPx(held.avg_entry_usd) : "–"}
          · P&amp;L <b class="${cls(held.unrealized_pnl_eur)}">${held.unrealized_pnl_eur != null ? `${fmtSignedEur(held.unrealized_pnl_eur)} (${fmtPct(held.unrealized_pnl_pct, 1, true)})` : "–"}</b>
          · Health <b>${held.health_score ?? "–"}/100</b> <span class="action-pill ${esc(held.action || "hold")}">${esc(held.action_label || "HOLD")}</span>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap">
          <button type="button" class="mini-btn act-primary" data-spot-manage="${esc(r.underlying)}">SL/TP &amp; Chart →</button>
          <button type="button" class="mini-btn" id="wbOpenPfBtn">Manage in Portfolio →</button>
        </div>
      </div>`
    : "";

  return `<div class="wb-dossier">
    ${heldBanner}
    <div class="wb-dhead">
      <div>
        <div class="wb-id">
          <span class="wb-sym">${esc(r.underlying)}</span>
          <span class="wb-name">${esc(r.name)}</span>
          <span class="tier-pill ${tm.cls}">${esc(tm.label)}</span>
          <span class="arch-pill">${esc(r.archetype)}</span>
          <span class="trad-pill ${trm.cls}">${esc(r.xstock || r.underlying)} · ${esc(trm.label)}</span>
          ${basisBadge}
        </div>
        <div class="wb-sub">
          ${esc(s.sector || (inst.is_etf ? "ETF" : "Equity"))}${s.industry ? ` · ${esc(s.industry)}` : ""}${s.country ? ` · ${esc(s.country)}` : ""}${s.market_cap ? ` · MCap <b>${fmtBigUsd(s.market_cap)}</b>` : ""}
          ${inst.kraken_mid ? ` · Kraken Spot <b>${fmtPx(inst.kraken_mid)}</b> (spread ${fmtNum(inst.kraken_spread_pct, 2)}%)` : ""}
          ${r.from_cache ? ` · <span class="muted">cached</span>` : ""}
        </div>
      </div>
      <div class="wb-dactions">
        <div class="wb-score-box">
          <div class="k">Dip Score</div>
          <div class="v">${r.score}<span>/100</span></div>
        </div>
        <button class="ghost" id="wbCmpBtn">${inCmp ? `${icon("check")}Comparing` : "+ Compare"}</button>
        <button class="ghost" id="wbRefreshBtn">${icon("refresh")}Refresh</button>
        ${hasGemini ? `<button class="ghost" id="wbAiBtn">${icon("spark")}AI Web Deep-Dive</button>` : ""}
        <button class="ghost" id="wbCloseBtn" title="Close dossier">${icon("close")}</button>
      </div>
    </div>

    <div class="wb-kpis">
      <div><div class="k">Last Price</div><div class="v">${fmtPx(t.price || r.underlying_close)}</div><div class="s ${cls(t.ret_1d)}">${fmtPct(t.ret_1d, 2, true)} 1d</div></div>
      <div><div class="k">Crash Week (1w)</div><div class="v ${cls(t.ret_1w)}">${fmtPct(t.ret_1w, 1, true)}</div><div class="s">vs SPY ${fmtPct(t.rel_1w_spy, 1, true)}</div></div>
      <div><div class="k">Off 52w High</div><div class="v down">${fmtPct(t.dd_52w, 1)}</div><div class="s">High ${fmtPx(t.peak_52w)}</div></div>
      <div><div class="k">RSI-14 / Vol</div><div class="v ${t.rsi14 <= 30 ? "down" : ""}">${fmtNum(t.rsi14, 1)}</div><div class="s">${t.vol_ratio ? `${t.vol_ratio}x avg vol` : "–"} · Z ${fmtNum(t.z_5d, 1)}</div></div>
      <div><div class="k">P/E · Fwd P/E</div><div class="v">${vm.pe_trailing ? fmtNum(vm.pe_trailing, 1) + "x" : "–"} · ${vm.pe_forward ? fmtNum(vm.pe_forward, 1) + "x" : "–"}</div><div class="s">PEG ${vm.peg ? fmtNum(vm.peg, 2) : "–"} · FCFy ${fmtPct(vm.fcf_yield_pct, 2)}</div></div>
      <div><div class="k">Street Target</div><div class="v up">${fmtPx(vm.target_mean)}</div><div class="s">${fmtPct(vm.upside_mean_pct, 1, true)} mean · ${fmtPct(vm.upside_low_pct, 1, true)} low</div></div>
      <div><div class="k">20d Bounce Rate</div><div class="v ${bt.win_20d >= 0.58 ? "up" : ""}">${bt.win_20d != null ? (bt.win_20d * 100).toFixed(0) + "%" : "–"}</div><div class="s">med ${fmtPct(bt.med_20d_pct, 1, true)} (n=${bt.n ?? 0})</div></div>
      <div><div class="k">Net Cash / Margin</div><div class="v ${cls(f.net_cash)}">${fmtBigUsd(f.net_cash)}</div><div class="s">GM ${fmtPct(f.gross_margin_pct, 0)} · FCFm ${fmtPct(f.fcf_margin_pct, 0)}</div></div>
    </div>

    <div class="wb-main-grid">
      <div class="wb-left">
        <div class="wb-card">
          <h4>6-Pillar Crash Dip Score</h4>
          ${renderPillarBars(r.pillars)}
        </div>

        ${renderRangeBarHtml(r)}

        <div class="wb-card">
          <h4>${esc(nar.headline || "Quantitative & Fundamental Assessment")}</h4>
          <p class="wb-thesis">${esc(nar.thesis || "")}</p>
          ${(cat.red_flags || []).length ? `<div class="flags">${cat.red_flags.map((rf) => `<span title="${esc(rf.detail)}">${icon("warn")} ${esc(rf.label)} (−${rf.penalty})</span>`).join("")}</div>` : ""}
          ${(cat.bull_cues || []).length ? `<div class="flags bull-flags">${cat.bull_cues.map((bc) => `<span title="${esc(bc.detail)}">${icon("check")} ${esc(bc.label)}</span>`).join("")}</div>` : ""}
          <div class="cases">
            <div class="bull"><h4>Why buy this dip</h4><ul>${(nar.bull_points || []).map((x) => `<li>${esc(x)}</li>`).join("") || "<li class='muted'>No major bullish catalysts flagged</li>"}</ul></div>
            <div class="bear"><h4>Key risks &amp; overhangs</h4><ul>${(nar.bear_points || []).map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>
          </div>
          ${r.deep_web ? `<div class="deep"><h4>Live Web Deep-Dive (${esc(r.deep_web.verdict || "checked")})</h4><p>${esc(r.deep_web.summary)}</p>${(r.deep_web.fresh_catalysts || []).length ? `<ul>${r.deep_web.fresh_catalysts.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}${(r.deep_web.sources || []).length ? `<div class="src">Sources: ${r.deep_web.sources.slice(0, 5).map((u) => `<a href="${esc(u.url)}" target="_blank" rel="noopener">${esc(u.title || "source")}</a>`).join(" · ")}</div>` : ""}</div>` : ""}
        </div>
      </div>

      <div class="wb-right">
        ${renderSpotTicketHtml(r, p)}
        <div class="chart wb-chart">
          <div class="chart-head">
            <span class="muted mini">${esc(r.underlying)} Daily · <span style="color:#6ea8fe">SMA20</span> · <span style="color:#f0b429">SMA50</span> · <span style="color:#c084fc">SMA200</span></span>
            <div class="chips" id="wbRangeChips">
              ${["3M", "6M", "1Y"].map((rg) => `<button type="button" data-rg="${rg}" class="${cstate.researchRange === rg ? "on" : ""}">${rg}</button>`).join("")}
            </div>
          </div>
          <svg id="wbChart_${esc(r.underlying)}"></svg>
        </div>
      </div>
    </div>

    <div class="tabs wb-tabs" id="wbTabs">
      <div class="tabbar">
        ${[
          ["financials", "Financials (4Y)"],
          ["analysts", "Analysts & Flows"],
          ["news", `News (${(r.news || []).length})`],
          ["kraken", "Kraken Spot Execution"],
          ["profile", "Profile & Backtest"],
        ]
          .map(([k, lbl]) => `<button type="button" data-wbtab="${k}" class="${cstate.researchTab === k ? "on" : ""}">${lbl}</button>`)
          .join("")}
      </div>
      <div class="tabpane" id="wbTabPane">${renderWorkbenchTab(r, cstate.researchTab)}</div>
    </div>
  </div>`;
}

function findSpotRow(sym) {
  const u = String(sym || "").toUpperCase();
  if (cstate.research && String(cstate.research.underlying || "").toUpperCase() === u) return cstate.research;
  return (cstate.rows || []).find((x) => String(x.underlying || "").toUpperCase() === u);
}

function quickSpotOrder(sym, useTranches = false) {
  const r = findSpotRow(sym);
  const p = r?.spot_plan;
  if (!r || !p) return;
  const eurusd = cstate.portfolio?.combined?.eurusd || 1.08;
  const pair = r.xstock ? `${r.xstock}/USD` : `${r.underlying}/USD`;
  const assetClass = r.inst?.asset_class || (r.xstock ? "tokenized_asset" : null);
  if (useTranches && (p.tranches || []).length >= 2) {
    cstate.handlers.onQuickExecute?.(
      "/api/trade/spot/order",
      { pair, asset_class: assetClass, side: "buy", order_type: "limit", tranches: p.tranches, eurusd },
      { label: `Stage 3-Tranche DCA ${r.underlying}` }
    );
  } else {
    const t1 = p.tranches?.[0];
    const px = t1?.price || p.entry_now || r.tech?.price || 0;
    const eur = t1?.eur || p.alloc_eur || 100;
    const vol = px > 0 ? Number(((eur * eurusd) / px).toFixed(6)) : null;
    if (!vol) return;
    cstate.handlers.onQuickExecute?.(
      "/api/trade/spot/order",
      { pair, asset_class: assetClass, side: "buy", order_type: "market", volume: vol, price: px, eurusd },
      { label: `Quick Buy T1 ${r.underlying} (${fmtEur(eur, 0)})` }
    );
  }
}

function openSpotTradeModal(sym, mode = "open_spot") {
  const r = findSpotRow(sym);
  const held = spotHeldFor(sym);
  const targetSym = held?.asset || r?.xstock || sym;
  const p = r?.spot_plan;
  cstate.handlers.onOpenTradeModal?.({
    venue: "spot",
    symbol: targetSym,
    mode,
    defaults: mode === "open_spot" && p ? {
      spot_eur: p.alloc_eur,
      stop_loss: p.invalidation,
      take_profit: p.target,
      tranches: p.tranches,
    } : {},
  });
}

function hydrateWorkbenchDossier(r) {
  drawDailyChart(`wbChart_${r.underlying}`, r, cstate.researchRange);
  $("#wbOpenPfBtn")?.addEventListener("click", () => {
    const held = spotHeldFor(r.underlying);
    cstate.handlers.onOpenPortfolioPosition?.(held?.asset || r.xstock || r.underlying, "spot");
  });
  $$("[data-spot-manage]", $("#crashWorkbench"))?.forEach((b) =>
    b.addEventListener("click", () => openSpotTradeModal(b.dataset.spotManage, "protect"))
  );
  $$("[data-spot-qbuy]", $("#crashWorkbench"))?.forEach((b) =>
    b.addEventListener("click", () => quickSpotOrder(b.dataset.spotQbuy, false))
  );
  $$("[data-spot-qtranches]", $("#crashWorkbench"))?.forEach((b) =>
    b.addEventListener("click", () => quickSpotOrder(b.dataset.spotQtranches, true))
  );
  $$("[data-spot-modal]", $("#crashWorkbench"))?.forEach((b) =>
    b.addEventListener("click", () => openSpotTradeModal(b.dataset.spotModal, "open_spot"))
  );
  $("#wbCloseBtn")?.addEventListener("click", () => {
    cstate.research = null;
    renderWorkbench();
  });
  $("#wbRefreshBtn")?.addEventListener("click", () => runTickerResearch(r.underlying, { refresh: true }));
  $("#wbAiBtn")?.addEventListener("click", () => runTickerResearch(r.underlying, { refresh: true, ai: true }));
  $("#wbCmpBtn")?.addEventListener("click", () => {
    toggleCompare(r);
    renderWorkbench();
  });
  $$("#wbRangeChips button").forEach((b) =>
    b.addEventListener("click", () => {
      cstate.researchRange = b.dataset.rg;
      $$("#wbRangeChips button").forEach((x) => x.classList.toggle("on", x === b));
      drawDailyChart(`wbChart_${r.underlying}`, r, cstate.researchRange);
    })
  );
  $$("#wbTabs .tabbar button").forEach((b) =>
    b.addEventListener("click", () => {
      cstate.researchTab = b.dataset.wbtab;
      $$("#wbTabs .tabbar button").forEach((x) => x.classList.toggle("on", x === b));
      $("#wbTabPane").innerHTML = renderWorkbenchTab(r, cstate.researchTab);
    })
  );
}

function renderPillarBars(pillars) {
  const p = pillars || {};
  const items = [
    ["dislocation", "Crash Dislocation", "18%"],
    ["quality", "Fundamental Quality", "24%"],
    ["valuation", "Valuation Safety", "20%"],
    ["technical", "Capitulation & Bounce", "18%"],
    ["safety", "Structural Safety", "12%"],
    ["execution", "Kraken Spot Fit", "8%"],
  ];
  return `<div class="pillars">${items
    .map(([k, lbl, w]) => {
      const v = p[k] ?? 0;
      const barCls = v >= 70 ? "up-bar" : v >= 45 ? "mid-bar" : "dn-bar";
      return `<div class="p-row">
        <span class="p-lbl">${lbl} <small>${w}</small></span>
        <span class="p-track"><i class="${barCls}" style="width:${Math.min(100, v)}%"></i></span>
        <span class="p-val">${v.toFixed(0)}</span>
      </div>`;
    })
    .join("")}</div>`;
}

function renderRangeBarHtml(r) {
  const t = r.tech || {};
  const vm = r.valuation_metrics || {};
  const cur = t.price || r.underlying_close;
  const lo52 = t.low_52w;
  const hi52 = t.peak_52w;
  const tgtLow = vm.target_low;
  const tgtMean = vm.target_mean;
  const tgtHigh = vm.target_high;
  const vals = [lo52, hi52, cur, tgtLow, tgtMean, tgtHigh].filter((x) => x != null && x > 0);
  if (vals.length < 2 || !cur) return "";
  const minV = Math.min(...vals) * 0.96;
  const maxV = Math.max(...vals) * 1.04;
  const pos = (v) => `${Math.max(1, Math.min(99, ((v - minV) / (maxV - minV)) * 100)).toFixed(1)}%`;

  const markers = [
    lo52 ? `<i class="rb-mk rb-lo" style="left:${pos(lo52)}" title="52w Low ${fmtPx(lo52)}"></i>` : "",
    hi52 ? `<i class="rb-mk rb-hi" style="left:${pos(hi52)}" title="52w High ${fmtPx(hi52)}"></i>` : "",
    tgtLow ? `<i class="rb-mk rb-tlo" style="left:${pos(tgtLow)}" title="Street Low Target ${fmtPx(tgtLow)}"></i>` : "",
    tgtMean ? `<i class="rb-mk rb-tmn" style="left:${pos(tgtMean)}" title="Street Mean Target ${fmtPx(tgtMean)}"></i>` : "",
    tgtHigh ? `<i class="rb-mk rb-thi" style="left:${pos(tgtHigh)}" title="Street High Target ${fmtPx(tgtHigh)}"></i>` : "",
    `<i class="rb-mk rb-cur" style="left:${pos(cur)}" title="Current ${fmtPx(cur)}"></i>`,
  ].join("");

  return `<div class="wb-card rb-card">
    <div class="rb-head"><h4>Price vs 52-Week Range &amp; Wall Street Consensus</h4><span class="muted">Current ${fmtPx(cur)}</span></div>
    <div class="rb-track">${markers}</div>
    <div class="rb-legend">
      ${lo52 ? `<span>52w Low <b>${fmtPx(lo52)}</b></span>` : ""}
      ${hi52 ? `<span>52w High <b>${fmtPx(hi52)}</b></span>` : ""}
      ${tgtLow ? `<span>Street Low <b>${fmtPx(tgtLow)}</b></span>` : ""}
      ${tgtMean ? `<span class="up">Street Mean <b>${fmtPx(tgtMean)}</b> (${fmtPct(vm.upside_mean_pct, 1, true)})</span>` : ""}
      ${tgtHigh ? `<span>Street High <b>${fmtPx(tgtHigh)}</b></span>` : ""}
    </div>
  </div>`;
}

function renderSpotTicketHtml(r, p) {
  if (!p) return `<div class="wb-card"><p class="muted">Insufficient price history for a 3-tranche spot plan.</p></div>`;
  const bt = r.dip_backtest || {};
  const trad = r.inst?.tradability;
  const tradeable = trad && trad !== "not_on_kraken";
  const convertOnly = trad === "convert_only";
  const held = spotHeldFor(r.underlying);
  const t1 = p.tranches?.[0];

  return `<div class="ticket">
    <div class="wb-card">
      <div class="tk-head">
        <h4>Spot 3-Tranche DCA Order Sheet (0x Leverage)</h4>
        <span class="muted">${esc(p.horizon)}</span>
      </div>
      <div class="tranches">
        ${(p.tranches || [])
          .map(
            (tr) => `<div class="tr-row">
              <div><b>${esc(tr.label)}</b><div class="muted mini">${esc(tr.trigger)}</div></div>
              <div class="num"><b>${fmtPx(tr.price)}</b><div class="muted mini">${tr.pct}% · ${fmtEur(tr.eur, 0)}</div></div>
            </div>`
          )
          .join("")}
      </div>
    </div>
    <div class="terms">
      <div><div class="k">Blended Entry</div><div class="v">${fmtPx(p.avg_entry)}</div></div>
      <div><div class="k">Recovery Target</div><div class="v up">${fmtPx(p.target)} <small>+${p.upside_pct}%</small></div></div>
      <div><div class="k">Invalidation Floor</div><div class="v down">${fmtPx(p.invalidation)} <small>−${p.downside_to_stop_pct}%</small></div></div>
      <div><div class="k">Spot Alloc (${p.alloc_pct}%)</div><div class="v">${fmtEur(p.alloc_eur, 0)} <small>${p.qty_est} sh</small></div></div>
      <div><div class="k">P(recover) · R:R</div><div class="v">${(p.p_recover * 100).toFixed(0)}% · ${p.rr}:1</div></div>
      <div><div class="k">Spot EV (net)</div><div class="v ${cls(p.ev_pct)}">${fmtPct(p.ev_pct, 1, true)} <small>${fmtSignedEur(p.ev_eur, 0)}</small></div></div>
    </div>
    <div class="probs">
      Empirical past dips (n=${bt.n ?? 0}): 5d win <b>${bt.win_5d != null ? (bt.win_5d * 100).toFixed(0) + "%" : "–"}</b> (${fmtPct(bt.med_5d_pct, 1, true)}) · 10d win <b>${bt.win_10d != null ? (bt.win_10d * 100).toFixed(0) + "%" : "–"}</b> (${fmtPct(bt.med_10d_pct, 1, true)}) · 20d win <b>${bt.win_20d != null ? (bt.win_20d * 100).toFixed(0) + "%" : "–"}</b> (${fmtPct(bt.med_20d_pct, 1, true)}) · Median MAE <span class="down">${fmtPct(bt.mae_20d_pct, 1)}</span> · Est. roundtrip spot cost ${p.roundtrip_cost_pct}% (fees + spread).
    </div>
    <div class="tm-quick-bar">
      ${tradeable && !convertOnly && t1 ? `<button type="button" class="mini-btn act-primary" data-spot-qbuy="${esc(r.underlying)}">${icon("bolt")}Quick Buy T1 (${fmtEur(t1.eur, 0)})</button>` : ""}
      ${tradeable && !convertOnly && (p.tranches || []).length >= 2 ? `<button type="button" class="mini-btn" data-spot-qtranches="${esc(r.underlying)}">${icon("bolt")}Stage 3-Tranche DCA</button>` : ""}
      ${tradeable && !convertOnly ? `<button type="button" class="mini-btn" data-spot-modal="${esc(r.underlying)}">Open Trade &amp; Chart →</button>` : ""}
      ${held ? `<button type="button" class="mini-btn" data-spot-manage="${esc(r.underlying)}">SL/TP / Sell Holding →</button>` : ""}
      ${convertOnly ? `<span class="mini muted">Kraken Convert-only asset (no Spot limit/market order book via API).</span>` : ""}
    </div>
  </div>`;
}

function renderWorkbenchTab(r, tab) {
  const f = r.financials || {};
  const an = r.analysts || {};
  const inst = r.inst || {};
  const s = r.summary || {};

  if (tab === "financials") {
    const periods = f.periods || [];
    if (!periods.length) {
      return `<p class="muted">${inst.is_etf ? "ETFs do not file corporate income statements. Use the Overview, Chart, and Kraken Spot tabs to evaluate basket exposure and crash dislocation." : "Annual financial statements were not returned by Nasdaq for this ticker."}</p>`;
    }
    const row = (lbl, arr) =>
      `<tr><td class="muted">${lbl}</td>${periods.map((_, i) => `<td class="num">${fmtBigUsd(arr?.[i])}</td>`).join("")}</tr>`;
    return `<div class="cols2">
      <table class="kv">
        <tr><th>Annual Statement (USD)</th>${periods.map((p) => `<th class="num">${esc(p)}</th>`).join("")}</tr>
        ${row("Total Revenue", f.revenue)}
        ${row("Gross Profit", f.gross_profit)}
        ${row("Operating Income", f.operating_income)}
        ${row("Net Income", f.net_income)}
        ${row("R&D Expense", f.rnd)}
        ${row("Operating Cash Flow", f.ocf)}
        ${row("Capital Expenditures", f.capex)}
        ${row("Free Cash Flow (OCF − CapEx)", f.fcf)}
      </table>
      <table class="kv">
        <tr><th>Quality &amp; Balance Sheet</th><th class="num">Latest</th></tr>
        <tr><td class="muted">Revenue Growth (YoY / 3Y CAGR)</td><td class="num ${cls(f.rev_growth_yoy_pct)}">${fmtPct(f.rev_growth_yoy_pct, 1, true)} / ${fmtPct(f.rev_cagr_3y_pct, 1, true)}</td></tr>
        <tr><td class="muted">Gross / Operating / Net Margin</td><td class="num">${fmtPct(f.gross_margin_pct, 1)} / ${fmtPct(f.op_margin_pct, 1)} / ${fmtPct(f.net_margin_pct, 1)}</td></tr>
        <tr><td class="muted">Free Cash Flow Margin</td><td class="num ${cls(f.fcf_margin_pct)}">${fmtPct(f.fcf_margin_pct, 1)}</td></tr>
        <tr><td class="muted">Total Cash &amp; ST Investments</td><td class="num">${fmtBigUsd(f.total_cash)}</td></tr>
        <tr><td class="muted">Total Debt</td><td class="num">${fmtBigUsd(f.total_debt)}</td></tr>
        <tr><td class="muted">Net Cash (Cash − Debt)</td><td class="num ${cls(f.net_cash)}">${fmtBigUsd(f.net_cash)}</td></tr>
        <tr><td class="muted">Current Ratio / Debt-to-Equity</td><td class="num">${f.current_ratio ?? "–"}x / ${f.debt_to_equity ?? "–"}x</td></tr>
        <tr><td class="muted">CapEx YoY / CapEx % of OCF</td><td class="num">${fmtPct(f.capex_yoy_pct, 1, true)} / ${fmtPct(f.capex_to_ocf_pct, 1)}</td></tr>
      </table>
    </div>`;
  }

  if (tab === "analysts") {
    const tgt = an.targets || {};
    const ea = an.earnings || {};
    const rat = an.ratings || {};
    const si = an.short_interest || {};
    const ins = an.insiders || {};
    const instH = an.institutions || {};
    return `<div class="cols2">
      <div>
        <table class="kv">
          <tr><th>Wall Street Consensus &amp; Flows</th><th class="num">Value</th></tr>
          <tr><td class="muted">Consensus Rating</td><td class="num">${esc(rat.mean_rating || "–")} ${tgt.total ? `(${tgt.buy}B / ${tgt.hold}H / ${tgt.sell}S)` : ""}</td></tr>
          <tr><td class="muted">Target Low / Mean / High</td><td class="num">${fmtPx(tgt.low)} / <b>${fmtPx(tgt.mean)}</b> / ${fmtPx(tgt.high)}</td></tr>
          <tr><td class="muted">3-Month Target Revision</td><td class="num ${cls(tgt.target_trend_3m_pct)}">${fmtPct(tgt.target_trend_3m_pct, 1, true)}</td></tr>
          <tr><td class="muted">Short Interest (${esc(si.date || "latest")})</td><td class="num">${si.shares ? `${(si.shares / 1e6).toFixed(1)}M sh · ${si.days_to_cover}d cover (${fmtPct(si.chg_pct, 1, true)})` : "–"}</td></tr>
          <tr><td class="muted">Insider Trades (3m / 12m)</td><td class="num">${ins.buys_3m != null ? `${ins.buys_3m} buys / ${ins.sells_3m} sells (3m) · ${ins.buys_12m}B/${ins.sells_12m}S (12m)` : "–"}</td></tr>
          <tr><td class="muted">Institutional Ownership</td><td class="num">${instH.ownership_pct != null ? `${instH.ownership_pct}%` : "–"}</td></tr>
        </table>
        ${(ea.quarters || []).length ? `<h4 class="mini muted" style="margin:12px 0 6px">Last 4 Quarters EPS Surprises (${ea.beats_4q}/4 beats, avg ${fmtPct(ea.avg_surprise_pct, 1, true)})</h4>
        <table class="kv"><tr><th>Quarter</th><th>Reported</th><th class="num">EPS</th><th class="num">Est</th><th class="num">Surprise</th></tr>
          ${ea.quarters.map((q) => `<tr><td>${esc(q.quarter)}</td><td class="muted">${esc(q.date)}</td><td class="num">${q.eps ?? "–"}</td><td class="num">${q.forecast ?? "–"}</td><td class="num ${cls(q.surprise_pct)}">${fmtPct(q.surprise_pct, 1, true)}</td></tr>`).join("")}
        </table>` : ""}
      </div>
      <div>
        ${rat.summary ? `<p class="mini" style="margin:0 0 10px">${esc(rat.summary)}</p>` : ""}
        ${(ins.recent || []).length ? `<h4 class="mini muted" style="margin:0 0 6px">Recent Insider Filings</h4>
        <table class="kv"><tr><th>Insider</th><th>Type</th><th class="num">Shares</th><th class="num">Date</th></tr>
          ${ins.recent.map((x) => `<tr><td>${esc(x.insider)}<br><small class="muted">${esc(x.relation)}</small></td><td>${esc(x.type)}</td><td class="num">${esc(x.shares)}</td><td class="num muted">${esc(x.date)}</td></tr>`).join("")}
        </table>` : `<p class="muted">No recent insider filings returned.</p>`}
      </div>
    </div>`;
  }

  if (tab === "news") {
    const items = r.news || [];
    if (!items.length) return `<p class="muted">No recent headlines in the last 7 days.</p>`;
    return `<ul class="news">${items
      .map((n) => {
        const v = n.lex ?? 0;
        const c = v > 0.15 ? "pos" : v < -0.15 ? "neg" : "neu";
        const lbl = v > 0.15 ? "bullish" : v < -0.15 ? "bearish" : "neutral";
        return `<li><span class="age">${ago(n.ts)} ago</span><span><a href="${esc(n.url)}" target="_blank" rel="noopener">${esc(n.title)}</a>${(n.tags || []).length ? `<span class="tags">${esc(n.tags.join(" · "))}</span>` : ""}<br><span class="src">${esc(n.source)}</span></span><span class="sent ${c}">${lbl}</span></li>`;
      })
      .join("")}</ul>`;
  }

  if (tab === "kraken") {
    const trm = TRAD_META[inst.tradability] || { label: inst.tradability, cls: "tno" };
    const basis = r.weekend_basis_pct;
    const tip =
      inst.tradability === "online_24_7"
        ? "Live 24/7 order book on Kraken Spot. Check weekend tracking basis before placing market orders — if basis > +1.5%, place resting limit orders near the US Friday close instead of chasing weekend illiquidity."
        : inst.tradability === "spot_market_hours"
          ? "Kraken Spot order book opens with US equity market hours (Mon–Fri). Pre-stage Tranche 1–3 limit orders at the open; EEA accounts may execute via Kraken Convert (instant buy) if order-book access is restricted."
          : inst.tradability === "convert_only"
            ? "Available on Kraken via xStocks Convert / Instant Buy rather than a public USD order book. Size conservatively and verify execution spread inside the Kraken app."
            : "Not currently listed as a Kraken xStock. Use this dossier for cross-market equity research or substitute a correlated Kraken xStock ETF (e.g., QQQx, SMHx, SPYx).";
    return `<div class="cols2">
      <table class="kv">
        <tr><td class="muted">Kraken xStock Symbol</td><td class="num"><b>${esc(r.xstock || "–")}</b> ${r.pair ? `(${esc(r.pair)})` : ""}</td></tr>
        <tr><td class="muted">Tradability Mode</td><td class="num"><span class="trad-pill ${trm.cls}">${esc(trm.label)}</span></td></tr>
        <tr><td class="muted">Kraken Bid / Ask / Mid</td><td class="num">${fmtPx(inst.kraken_bid)} / ${fmtPx(inst.kraken_ask)} / <b>${fmtPx(inst.kraken_mid)}</b></td></tr>
        <tr><td class="muted">Kraken Spread · 24h Vol</td><td class="num">${inst.kraken_spread_pct != null ? inst.kraken_spread_pct.toFixed(2) + "%" : "–"} · ${fmtBigUsd(inst.kraken_vol_24h_usd)}</td></tr>
        <tr><td class="muted">Underlying US Close</td><td class="num">${fmtPx(r.underlying_close)} (${esc(r.price_source)})</td></tr>
        <tr><td class="muted">Weekend / Live Tracking Basis</td><td class="num ${basis != null && basis >= 1.5 ? "warn-t" : cls(basis ? -basis : 0)}">${fmtPct(basis, 2, true)}</td></tr>
        <tr><td class="muted">Cohorts</td><td class="num">${esc((inst.cohorts || []).join(" · ") || "Broad Market")}</td></tr>
      </table>
      <div>
        <h4 class="mini muted" style="margin:0 0 6px">Spot Execution Guidance</h4>
        <p class="mini" style="margin:0 0 10px">${esc(tip)}</p>
        <p class="mini muted">Zero leverage · Zero funding rate · Zero forced liquidation. Tokenized xStocks track 1:1 underlying shares via Backed Finance collateral; verify your EEA/regional eligibility inside Kraken before staging orders.</p>
      </div>
    </div>`;
  }

  // Profile & Backtest
  const t = r.tech || {};
  return `<div class="cols2">
    <div>
      <h4 class="mini muted" style="margin:0 0 6px">Company Overview</h4>
      <p class="mini" style="margin:0 0 12px">${esc(an.description || `${r.name} (${r.underlying}) — ${s.sector || "Equity"}${s.industry ? ", " + s.industry : ""}.`)}</p>
      ${r.ai ? `<div class="why"><b>Gemini AI Synthesis (${esc(r.ai.dip_quality || "assessed")}):</b> ${esc(r.ai.thesis || "")}<br><span class="muted">Entry strategy: ${esc(r.ai.entry_strategy || "")}</span></div>` : ""}
    </div>
    <table class="kv">
      <tr><th>Technicals &amp; Support Levels</th><th class="num">Value</th></tr>
      <tr><td class="muted">Returns 1d / 1w / 1m / 3m / 6m</td><td class="num">${[t.ret_1d, t.ret_1w, t.ret_1m, t.ret_3m, t.ret_6m].map((v) => `<span class="${cls(v)}">${fmtPct(v, 1, true)}</span>`).join(" / ")}</td></tr>
      <tr><td class="muted">SMA 20 / 50 / 200</td><td class="num">${fmtPx(t.sma20)} / ${fmtPx(t.sma50)} / ${fmtPx(t.sma200)}</td></tr>
      <tr><td class="muted">vs SMA50 / vs SMA200</td><td class="num">${fmtPct(t.vs_sma50, 1, true)} / ${fmtPct(t.vs_sma200, 1, true)}</td></tr>
      <tr><td class="muted">ATR-14 / Ann. Realized Vol</td><td class="num">${fmtPx(t.atr14)} (${fmtPct(t.atr_pct, 1)}) / ${fmtPct(t.ann_vol, 0)}</td></tr>
      <tr><td class="muted">Beta vs SPY / Down Streak</td><td class="num">${fmtNum(t.beta_est, 2)} / ${t.down_streak ?? 0}d</td></tr>
      <tr><td class="muted">Key Support Levels</td><td class="num">${(t.support || []).map(fmtPx).join(" · ") || "–"}</td></tr>
      <tr><td class="muted">Key Resistance Levels</td><td class="num">${(t.resistance || []).map(fmtPx).join(" · ") || "–"}</td></tr>
    </table>
  </div>`;
}

// ---------- Comparison Tray (up to 3 stocks) ----------
function toggleCompare(rec) {
  const idx = cstate.compare.findIndex((x) => x.underlying === rec.underlying);
  if (idx >= 0) {
    cstate.compare.splice(idx, 1);
  } else {
    if (cstate.compare.length >= 3) cstate.compare.shift();
    cstate.compare.push(rec);
  }
  renderCompareTray();
}

function renderCompareTray() {
  const el = $("#crashCompare");
  if (!el) return;
  if (!cstate.compare.length) {
    el.hidden = true;
    el.innerHTML = "";
    return;
  }
  el.hidden = false;
  const cols = cstate.compare;
  const metricRows = [
    ["Verdict & Score", (r) => `<span class="tier-pill ${(TIER_META[r.tier] || {}).cls || ""}">${esc((TIER_META[r.tier] || {}).label || r.tier)}</span> <b>${r.score}</b>`],
    ["Price · 1w Crash", (r) => `${fmtPx(r.tech?.price || r.underlying_close)} · <span class="${cls(r.tech?.ret_1w)}">${fmtPct(r.tech?.ret_1w, 1, true)}</span>`],
    ["From 52w High · RSI-14", (r) => `<span class="down">${fmtPct(r.tech?.dd_52w, 1)}</span> · RSI ${fmtNum(r.tech?.rsi14, 1)}`],
    ["Pillars (Dis/Qual/Val/Tech/Safe)", (r) => `${r.pillars?.dislocation ?? "–"} / ${r.pillars?.quality ?? "–"} / ${r.pillars?.valuation ?? "–"} / ${r.pillars?.technical ?? "–"} / ${r.pillars?.safety ?? "–"}`],
    ["P/E · Fwd P/E · PEG", (r) => `${r.valuation_metrics?.pe_trailing ? fmtNum(r.valuation_metrics.pe_trailing, 1) + "x" : "–"} · ${r.valuation_metrics?.pe_forward ? fmtNum(r.valuation_metrics.pe_forward, 1) + "x" : "–"} · ${fmtNum(r.valuation_metrics?.peg, 2)}`],
    ["Street Target (Upside)", (r) => `${fmtPx(r.valuation_metrics?.target_mean)} <span class="${cls(r.valuation_metrics?.upside_mean_pct)}">(${fmtPct(r.valuation_metrics?.upside_mean_pct, 1, true)})</span>`],
    ["Gross / FCF Margin · Net Cash", (r) => `${fmtPct(r.financials?.gross_margin_pct, 0)} / ${fmtPct(r.financials?.fcf_margin_pct, 0)} · ${fmtBigUsd(r.financials?.net_cash)}`],
    ["20d Dip Bounce Win (Med)", (r) => `${r.dip_backtest?.win_20d != null ? (r.dip_backtest.win_20d * 100).toFixed(0) + "%" : "–"} (${fmtPct(r.dip_backtest?.med_20d_pct, 1, true)})`],
    ["3-Tranche Avg → Target (R:R)", (r) => r.spot_plan ? `${fmtPx(r.spot_plan.avg_entry)} → <span class="up">${fmtPx(r.spot_plan.target)}</span> (${r.spot_plan.rr}:1)` : "–"],
    ["Kraken Spot", (r) => `${esc(r.xstock || "–")} (${esc((TRAD_META[r.inst?.tradability] || {}).label || "–")}) · Basis ${fmtPct(r.weekend_basis_pct, 2, true)}`],
  ];

  el.innerHTML = `<div class="cmp-head">
      <h3>Side-by-Side Comparison (${cols.length}/3)</h3>
      <button class="ghost" id="cmpClear">Clear</button>
    </div>
    <div class="table-wrap"><table class="kv cmp-tbl">
      <tr><th>Metric</th>${cols.map((r) => `<th class="num"><b>${esc(r.underlying)}</b> <button class="cmp-x" data-rm="${esc(r.underlying)}" title="Remove">×</button></th>`).join("")}</tr>
      ${metricRows.map(([lbl, fn]) => `<tr><td class="muted">${lbl}</td>${cols.map((r) => `<td class="num">${fn(r)}</td>`).join("")}</tr>`).join("")}
    </table></div>`;
  $("#cmpClear").addEventListener("click", () => {
    cstate.compare = [];
    renderCompareTray();
    renderWorkbench();
  });
  $$(".cmp-x", el).forEach((b) =>
    b.addEventListener("click", () => {
      cstate.compare = cstate.compare.filter((x) => x.underlying !== b.dataset.rm);
      renderCompareTray();
      renderWorkbench();
    })
  );
}

// ---------- Ranked Scanner Table ----------
function sortCrashVal(r, key) {
  switch (key) {
    case "rank": return r.rank;
    case "underlying": return r.underlying;
    case "tier": return { strong_buy: 0, accumulate: 1, speculative: 2, defensive: 3, avoid: 4 }[r.tier] ?? 9;
    case "score": return r.score;
    case "r1w": return r.tech?.ret_1w;
    case "dd52": return r.tech?.dd_52w;
    case "rsi": return r.tech?.rsi14;
    case "quality": return r.pillars?.quality;
    case "upside": return r.valuation_metrics?.upside_mean_pct;
    case "bounce": return r.dip_backtest?.win_20d;
    case "ev": return r.spot_plan?.ev_pct;
  }
  return 0;
}

function filteredCrashRows() {
  const { tier, trad, sector, q } = cstate.filters;
  const qq = q.trim().toLowerCase();
  let rows = cstate.rows.filter((r) => {
    if (qq) {
      return (
        r.underlying.toLowerCase().includes(qq) ||
        (r.xstock || "").toLowerCase().includes(qq) ||
        (r.name || "").toLowerCase().includes(qq) ||
        (r.archetype || "").toLowerCase().includes(qq) ||
        (r.summary?.sector || "").toLowerCase().includes(qq)
      );
    }
    if (tier === "holdings" && !spotHeldFor(r.underlying)) return false;
    if (tier === "actionable" && !["strong_buy", "accumulate"].includes(r.tier)) return false;
    if (!["actionable", "holdings", "all"].includes(tier) && r.tier !== tier) return false;
    if (trad === "online_24_7" && r.inst?.tradability !== "online_24_7") return false;
    if (trad === "spot_book" && !["online_24_7", "spot_market_hours"].includes(r.inst?.tradability)) return false;
    if (sector && r.summary?.sector_etf !== sector) return false;
    return true;
  });
  const { key, asc } = cstate.sort;
  rows.sort((a, b) => {
    const va = sortCrashVal(a, key);
    const vb = sortCrashVal(b, key);
    const d = typeof va === "string" ? String(va).localeCompare(String(vb)) : (va ?? -1e9) - (vb ?? -1e9);
    return asc ? d : -d;
  });
  return rows;
}

function crashRowHtml(r) {
  const t = r.tech || {};
  const vm = r.valuation_metrics || {};
  const bt = r.dip_backtest || {};
  const p = r.spot_plan || {};
  const tm = TIER_META[r.tier] || { label: r.tier, cls: "avd" };
  const trm = TRAD_META[r.inst?.tradability] || { label: "–", cls: "tno" };
  const dim = r.tier === "avoid";
  const flagged = (r.catalysts?.red_flags || []).length
    ? `<span class="flag-dot" title="${esc(r.catalysts.red_flags.map((x) => x.label).join("\n"))}"></span>`
    : "";
  const isOpen = cstate.open.has(r.underlying);
  const held = spotHeldFor(r.underlying);
  const heldTag = held
    ? `<span class="held-tag" title="Held on Kraken Spot · ${held.action_label || "HOLD"}">HELD ${fmtEur(held.value_eur, 0)}</span>`
    : "";

  return `<tr class="row ${dim ? "dim" : ""} ${isOpen ? "open" : ""}" data-csym="${esc(r.underlying)}" tabindex="0" aria-expanded="${isOpen}">
    <td class="rank num">${r.rank ?? ""}</td>
    <td>
      <div class="tk">
        <b>${esc(r.underlying)} <span class="trad-pill ${trm.cls}">${esc(trm.label)}</span>${heldTag}${flagged}</b>
        <span>${esc(r.name)} · ${esc(r.archetype)}</span>
      </div>
    </td>
    <td><span class="tier-pill ${tm.cls}">${esc(tm.label)}</span></td>
    <td class="num"><span class="score"><span class="b"><i style="width:${r.score || 0}%"></i></span>${r.score ?? 0}</span></td>
    <td class="num ${cls(t.ret_1w)}">${fmtPct(t.ret_1w, 1, true)}</td>
    <td class="num down">${fmtPct(t.dd_52w, 1)}</td>
    <td class="num ${t.rsi14 != null && t.rsi14 <= 32 ? "down" : ""}">${fmtNum(t.rsi14, 1)}</td>
    <td class="num">${r.pillars?.quality != null ? r.pillars.quality.toFixed(0) : "–"}</td>
    <td class="num ${cls(vm.upside_mean_pct)}">${fmtPct(vm.upside_mean_pct, 1, true)}</td>
    <td class="num">${bt.win_20d != null ? (bt.win_20d * 100).toFixed(0) + "%" : "–"}</td>
    <td class="num">${fmtPx(p.entry_now)}</td>
    <td class="num up">${fmtPx(p.target)}</td>
    <td class="num ${cls(p.ev_pct)}">${fmtPct(p.ev_pct, 1, true)}</td>
    <td class="num row-acts">
      <button type="button" class="mini-btn" data-act="research" data-sym="${esc(r.underlying)}" title="Open full dossier in Research Workbench">Research</button>
      ${r.inst?.tradability && r.inst.tradability !== "not_on_kraken" && r.inst.tradability !== "convert_only" ? `<button type="button" class="mini-btn" data-spot-modal="${esc(r.underlying)}" title="Interactive chart & Spot order ticket">Trade</button>` : ""}
      <button type="button" class="mini-btn" data-act="cmp" data-sym="${esc(r.underlying)}" title="Add to side-by-side comparison">+Cmp</button>
    </td>
  </tr>
  <tr class="detail" data-cfor="${esc(r.underlying)}"><td colspan="14"><div class="expander ${isOpen ? "open" : ""}"><div>${isOpen ? crashDetailHtml(r) : ""}</div></div></td></tr>`;
}

function crashDetailHtml(r) {
  const nar = r.narrative || {};
  const cat = r.catalysts || {};
  const p = r.spot_plan;
  return `<div class="panel">
    <div class="verdict">
      <h3>${esc(nar.headline || r.name)}</h3>
      <p class="thesis">${esc(nar.thesis || "")}</p>
      ${renderPillarBars(r.pillars)}
      ${(cat.red_flags || []).length ? `<div class="flags" style="margin-top:10px">${cat.red_flags.map((rf) => `<span title="${esc(rf.detail)}">${icon("warn")} ${esc(rf.label)}</span>`).join("")}</div>` : ""}
      <div class="cases" style="margin-top:12px">
        <div class="bull"><h4>Why buy this dip</h4><ul>${(nar.bull_points || []).map((x) => `<li>${esc(x)}</li>`).join("") || "<li class='muted'>None</li>"}</ul></div>
        <div class="bear"><h4>Risks</h4><ul>${(nar.bear_points || []).map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>
      </div>
      <div style="display:flex;gap:8px;margin-top:8px">
        <button type="button" class="ghost" data-act="research" data-sym="${esc(r.underlying)}">Open full dossier in Research Workbench →</button>
        <button type="button" class="ghost" data-act="cmp" data-sym="${esc(r.underlying)}">+ Compare</button>
      </div>
    </div>
    <div>
      ${renderSpotTicketHtml(r, p)}
      <div class="chart" style="margin-top:10px">
        <div class="chart-head"><span class="muted mini">${esc(r.underlying)} Daily · 6M · SMA20/50/200 + 3-Tranche Plan</span></div>
        <svg id="rowChart_${esc(r.underlying)}"></svg>
      </div>
    </div>
  </div>`;
}

function renderCrashTable() {
  const rows = filteredCrashRows();
  const tbody = $("#crashRows");
  if (!tbody) return;
  tbody.innerHTML = rows.map(crashRowHtml).join("");
  $("#crashCount").textContent = cstate.rows.length ? `${rows.length} of ${cstate.rows.length} xStocks` : "";

  const pill = $("#crashSectorPill");
  if (pill) {
    if (cstate.filters.sector) {
      const secObj = (cstate.macro?.sectors || []).find((s) => s.symbol === cstate.filters.sector);
      pill.hidden = false;
      pill.innerHTML = `Sector: <b>${esc(secObj?.label || cstate.filters.sector)}</b> <button type="button" id="clearSecBtn">×</button>`;
      $("#clearSecBtn").addEventListener("click", () => {
        cstate.filters.sector = null;
        renderMacroSection();
        renderCrashTable();
      });
    } else {
      pill.hidden = true;
    }
  }

  const empty = $("#crashEmpty");
  if (!cstate.rows.length) {
    empty.hidden = false;
    empty.innerHTML = `<h2>No crash dip scan yet</h2><p>Click <b>Scan crash dips</b> above to run the full 7-stage top-down scan across Kraken Spot xStocks (1Y price history, 4Y financial statements, Wall Street targets, empirical dip-bounce backtests, crash red-flag NLP, and 3-tranche spot plans). You can also use the <b>Ticker Research Workbench</b> above right now to investigate any stock immediately.</p>`;
  } else if (!rows.length) {
    empty.hidden = false;
    empty.innerHTML = `<h2>No tickers match current filters</h2><p>Switch to <b>All</b> or clear the sector/search filter to view every scanned xStock.</p>`;
  } else {
    empty.hidden = true;
  }

  $$("#crashGrid th[data-csort]").forEach((th) => {
    th.classList.toggle("sorted", th.dataset.csort === cstate.sort.key);
    th.classList.toggle("asc", th.dataset.csort === cstate.sort.key && cstate.sort.asc);
  });

  rows.forEach((r) => {
    if (cstate.open.has(r.underlying)) {
      drawDailyChart(`rowChart_${r.underlying}`, r, "6M");
    }
  });
}

function toggleCrashRow(sym) {
  const r = cstate.rows.find((x) => x.underlying === sym);
  if (!r) return;
  const tr = document.querySelector(`#crashRows tr.row[data-csym="${sym}"]`);
  const exp = document.querySelector(`#crashRows tr.detail[data-cfor="${sym}"] .expander`);
  if (!tr || !exp) return;
  if (cstate.open.has(sym)) {
    cstate.open.delete(sym);
    tr.classList.remove("open");
    tr.setAttribute("aria-expanded", "false");
    exp.classList.remove("open");
  } else {
    cstate.open.add(sym);
    tr.classList.add("open");
    tr.setAttribute("aria-expanded", "true");
    exp.firstElementChild.innerHTML = crashDetailHtml(r);
    drawDailyChart(`rowChart_${r.underlying}`, r, "6M");
    requestAnimationFrame(() => exp.classList.add("open"));
  }
}

function bindBoardEvents() {
  const board = $("#crashBoard");
  if (!board) return;
  $$(".chips[data-cfilter]", board).forEach((g) =>
    g.addEventListener("click", (e) => {
      const b = e.target.closest("button");
      if (!b) return;
      cstate.filters[g.dataset.cfilter] = b.dataset.v;
      $$("button", g).forEach((x) => x.classList.toggle("on", x === b));
      renderCrashTable();
    })
  );
  $("#crashTableSearch").addEventListener("input", (e) => {
    cstate.filters.q = e.target.value;
    renderCrashTable();
  });
  $$("#crashGrid th[data-csort]").forEach((th) =>
    th.addEventListener("click", () => {
      const k = th.dataset.csort;
      cstate.sort = {
        key: k,
        asc: cstate.sort.key === k ? !cstate.sort.asc : ["rank", "underlying", "tier", "r1w", "dd52", "rsi"].includes(k),
      };
      renderCrashTable();
    })
  );
  $("#crashRows").addEventListener("click", (e) => {
    const qBuy = e.target.closest("[data-spot-qbuy]");
    if (qBuy) {
      e.stopPropagation();
      quickSpotOrder(qBuy.dataset.spotQbuy, false);
      return;
    }
    const qTr = e.target.closest("[data-spot-qtranches]");
    if (qTr) {
      e.stopPropagation();
      quickSpotOrder(qTr.dataset.spotQtranches, true);
      return;
    }
    const mSpot = e.target.closest("[data-spot-modal]");
    if (mSpot) {
      e.stopPropagation();
      openSpotTradeModal(mSpot.dataset.spotModal, "open_spot");
      return;
    }
    const mManage = e.target.closest("[data-spot-manage]");
    if (mManage) {
      e.stopPropagation();
      openSpotTradeModal(mManage.dataset.spotManage, "protect");
      return;
    }
    const actBtn = e.target.closest("[data-act]");
    if (actBtn) {
      e.stopPropagation();
      const sym = actBtn.dataset.sym;
      if (actBtn.dataset.act === "research") {
        $("#wbInput").value = sym;
        runTickerResearch(sym);
        $("#crashWorkbench")?.scrollIntoView({ behavior: "smooth", block: "start" });
      } else if (actBtn.dataset.act === "cmp") {
        const rec = cstate.rows.find((x) => x.underlying === sym);
        if (rec) toggleCompare(rec);
      }
      return;
    }
    const tr = e.target.closest("tr.row");
    if (tr && !e.target.closest("a")) toggleCrashRow(tr.dataset.csym);
  });
}

function renderCrashFoot() {
  const el = $("#crashFoot");
  const sm = cstate.scan?.summary;
  if (!el || !sm) {
    if (el) el.innerHTML = "";
    return;
  }
  const cov = sm.coverage || {};
  const bt = sm.pooled_dip_backtest || {};
  el.innerHTML = `
    <div>Coverage: <b>${cov.scanned}</b> Kraken Spot xStocks analysed (${cov.with_financials} with 4Y corporate financials) out of <b>${cov.kraken_spot_pairs}</b> Kraken Spot pairs &amp; <b>${cov.kraken_convert_catalog}</b> total Convert xStocks. Cross-universe empirical dip base rate: <b>${bt.win_20d != null ? (bt.win_20d * 100).toFixed(0) + "%" : "–"}</b> 20d bounce win rate (n=${bt.n ?? 0} prior dips).</div>
    <div>Spot xStocks only (0x leverage, no forced liquidation). Data from Kraken Spot API, Nasdaq Data API, Cboe VIX, US Treasury, and Google/Bing News. Research &amp; probabilities are estimates, not financial advice; verify Kraken EU/regional order-book vs Convert availability before executing.</div>
  `;
}

// ---------- SVG Daily Candlestick + SMA(20/50/200) + 3-Tranche Chart ----------
function niceStep(raw) {
  const p = Math.pow(10, Math.floor(Math.log10(Math.max(raw, 1e-6))));
  const f = raw / p;
  return (f < 1.5 ? 1 : f < 3 ? 2 : f < 7 ? 5 : 10) * p;
}

function drawDailyChart(svgId, rec, range = "6M") {
  const svg = document.getElementById(svgId);
  if (!svg) return;
  const full = rec.chart || [];
  const W = Math.max(320, Math.round(svg.clientWidth || 580));
  const H = Math.round(svg.clientHeight || 240);
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  if (!full.length) {
    svg.innerHTML = `<text x="${W / 2}" y="${H / 2}" fill="currentColor" text-anchor="middle" opacity=".5" font-size="12">No daily chart data</text>`;
    return;
  }
  const lim = range === "3M" ? 65 : range === "6M" ? 130 : 252;
  const data = full.slice(-lim);
  const p = rec.spot_plan || {};
  const padR = 92, padT = 10, padB = 22, plotW = W - padR;

  let lo = Math.min(...data.map((d) => d[3]));
  let hi = Math.max(...data.map((d) => d[2]));
  const held = spotHeldFor(rec.underlying);
  for (const v of [p.target, p.invalidation, p.tranches?.[2]?.price, held?.avg_entry_usd]) {
    if (v && v > 0) {
      lo = Math.min(lo, v);
      hi = Math.max(hi, v);
    }
  }
  const span = hi - lo || hi * 0.02;
  lo -= span * 0.05;
  hi += span * 0.05;
  const y = (v) => padT + (1 - (v - lo) / (hi - lo)) * (H - padT - padB);
  const n = data.length;
  const cw = plotW / n;

  const css = getComputedStyle(document.documentElement);
  const gv = (k) => css.getPropertyValue(k).trim();
  const up = gv("--up"), down = gv("--down"), faint = gv("--faint"), blue = gv("--blue"), grid = gv("--line-soft"), ink = gv("--bg");

  let g = "";
  const step = niceStep((hi - lo) / 5);
  for (let t = Math.ceil(lo / step) * step; t <= hi; t += step) {
    g += `<line x1="0" x2="${plotW}" y1="${y(t)}" y2="${y(t)}" stroke="${grid}" stroke-width="1"/><text x="${plotW + 8}" y="${y(t) + 4}" fill="${faint}" font-size="11">${fmtPx(t)}</text>`;
  }

  // Time labels
  const every = Math.max(1, Math.round(n / 6));
  for (let i = every; i < n; i += every) {
    const d = new Date(data[i][0] * 1000);
    const label = d.toLocaleDateString([], { month: "short", day: "numeric" });
    g += `<text x="${i * cw + cw / 2}" y="${H - 6}" fill="${faint}" font-size="10.5" text-anchor="middle">${label}</text>`;
  }

  // Candles
  data.forEach((d, i) => {
    const [, o, h, l, c] = d;
    const x = i * cw + cw / 2;
    const col = c >= o ? up : down;
    g += `<line x1="${x}" x2="${x}" y1="${y(h)}" y2="${y(l)}" stroke="${col}" stroke-width="1"/>`;
    const top = y(Math.max(o, c));
    const bh = Math.max(1, Math.abs(y(o) - y(c)));
    g += `<rect x="${x - cw * 0.34}" y="${top}" width="${Math.max(1, cw * 0.68)}" height="${bh}" fill="${col}"/>`;
  });

  // Moving averages (SMA20 idx 7, SMA50 idx 8, SMA200 idx 9)
  const smaLines = [
    [7, "#6ea8fe"],
    [8, "#f0b429"],
    [9, "#c084fc"],
  ];
  for (const [idx, col] of smaLines) {
    let pts = [];
    data.forEach((d, i) => {
      if (d[idx] != null && d[idx] >= lo && d[idx] <= hi) {
        pts.push(`${(i * cw + cw / 2).toFixed(1)},${y(d[idx]).toFixed(1)}`);
      }
    });
    if (pts.length > 2) {
      g += `<polyline fill="none" stroke="${col}" stroke-width="1.2" opacity="0.85" points="${pts.join(" ")}"/>`;
    }
  }

  // Spot plan levels: Target, T1, T2, T3, Invalidation + User Avg Entry if held
  const lvls = [
    [p.target, up, "Tgt", "4 3", ink],
    [held?.avg_entry_usd, "#f59e0b", "MyAvg", "2 3", ink],
    [p.tranches?.[0]?.price, blue, "T1", "3 3", "#fff"],
    [p.tranches?.[1]?.price, "#7dd3fc", "T2", "3 3", ink],
    [p.tranches?.[2]?.price, "#38bdf8", "T3", "3 3", ink],
    [p.invalidation, down, "Inv", "4 3", ink],
  ].filter((l) => l[0]);

  const tags = lvls.map((l) => ({ l, ty: y(l[0]) })).sort((a, b) => a.ty - b.ty);
  for (let i = 1; i < tags.length; i++) {
    if (tags[i].ty - tags[i - 1].ty < 17) tags[i].ty = tags[i - 1].ty + 17;
  }
  for (const { l: [val, col, lbl, dash, txt], ty } of tags) {
    g += `<line x1="0" x2="${plotW}" y1="${y(val)}" y2="${y(val)}" stroke="${col}" stroke-width="1" stroke-dasharray="${dash}" opacity="0.9"/>`;
    g += `<rect x="${plotW + 2}" y="${ty - 8}" width="${padR - 4}" height="16" rx="2" fill="${col}"/><text x="${plotW + 6}" y="${ty + 3.5}" fill="${txt}" font-size="10.5" font-weight="500">${lbl} ${fmtPx(val).replace("$", "")}</text>`;
  }

  svg.innerHTML = g;
}

// ---------- Public init & lifecycle ----------
export async function initCrash() {
  if (cstate.inited) return;
  cstate.inited = true;
  try {
    const saved = localStorage.getItem("remora_crash_mode");
    if (saved === "spot" || saved === "perps") cstate.mode = saved;
  } catch {
    // ignore
  }
  mountSkeleton();
  connectCrashSSE();
  await loadCrashStatus();
  mountActiveBoard();
  const m = cstate.mode;
  await Promise.all([loadCrashLatest(m), loadCrashCatalog(m)]);
  if (m === "perps") {
    if (!cstate.perps.macro) await loadCrashMacro(false, "perps");
    else renderPerpMacroSection(perpCtx());
  } else {
    if (!cstate.macro) await loadCrashMacro(false, "spot");
    else renderMacroSection();
  }
  window.addEventListener("resize", () => {
    if (cstate.mode === "perps") {
      const ps = cstate.perps;
      if (ps.research) drawPerpChart(`pwbChart_${ps.research.symbol}`, ps.research, ps.researchChartTf, ps.sideView[ps.research.symbol]);
      ps.rows.filter((r) => ps.open.has(r.symbol)).forEach((r) => drawPerpChart(`prowChart_${r.symbol}`, r, "4h", ps.sideView[r.symbol]));
    } else {
      if (cstate.research) drawDailyChart(`wbChart_${cstate.research.underlying}`, cstate.research, cstate.researchRange);
      cstate.rows.filter((r) => cstate.open.has(r.underlying)).forEach((r) => drawDailyChart(`rowChart_${r.underlying}`, r, "6M"));
    }
  });
}

export function onCrashSettingsUpdated(settings) {
  if (!settings) return;
  cstate.scope = settings.crash_scan_scope || cstate.scope;
  cstate.capitalEur = settings.spot_capital_eur || cstate.capitalEur;
  cstate.perps.capitalEur = settings.capital_eur || cstate.perps.capitalEur;
  cstate.perps.riskProfile = settings.risk_profile || cstate.perps.riskProfile;
  cstate.perps.maxPositions = settings.max_positions || cstate.perps.maxPositions;
  if (cstate.inited) {
    if (cstate.mode === "perps") renderPerpMacroSection(perpCtx());
    else renderMacroSection();
  }
}

export function setPortfolioData(pfData) {
  cstate.portfolio = pfData;
  setPerpPortfolioLookup(pfData?.lookup?.deriv_by_symbol || {});
  if (cstate.inited) {
    renderActiveCrashView();
  }
}

export function setCrashHandlers(handlers = {}) {
  cstate.handlers = { ...cstate.handlers, ...handlers };
}

export async function openCrashResearch(symbol, mode = "spot") {
  if (!cstate.inited) await initCrash();
  if (mode !== cstate.mode) {
    await switchCrashMode(mode);
  }
  if (mode === "perps") {
    const inp = $("#pwbInput");
    if (inp) inp.value = symbol;
    await runPerpResearch(symbol);
  } else {
    const inp = $("#wbInput");
    if (inp) inp.value = symbol;
    await runTickerResearch(symbol);
  }
  $("#crashWorkbench")?.scrollIntoView({ behavior: "smooth", block: "start" });
}

export async function triggerCrashScanFromExternal(mode = "spot") {
  if (!cstate.inited) await initCrash();
  if (mode !== cstate.mode) {
    await switchCrashMode(mode);
  }
  if (cstate.running) return;
  if (mode === "perps") {
    await perpCtx().onStartPerpScan();
  } else {
    $("#crashScanBtn")?.click();
  }
}

export function onCrashViewShown() {
  if (!cstate.inited) {
    initCrash();
    return;
  }
  if (cstate.mode === "perps") {
    const ps = cstate.perps;
    if (ps.research) {
      requestAnimationFrame(() => drawPerpChart(`pwbChart_${ps.research.symbol}`, ps.research, ps.researchChartTf, ps.sideView[ps.research.symbol]));
    }
    ps.rows.filter((r) => ps.open.has(r.symbol)).forEach((r) => {
      requestAnimationFrame(() => drawPerpChart(`prowChart_${r.symbol}`, r, "4h", ps.sideView[r.symbol]));
    });
  } else {
    if (cstate.research) {
      requestAnimationFrame(() => drawDailyChart(`wbChart_${cstate.research.underlying}`, cstate.research, cstate.researchRange));
    }
    cstate.rows.filter((r) => cstate.open.has(r.underlying)).forEach((r) => {
      requestAnimationFrame(() => drawDailyChart(`rowChart_${r.underlying}`, r, "6M"));
    });
  }
}
