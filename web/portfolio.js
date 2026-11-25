// Remora Portfolio Manager (Kraken Futures positions + visual health & Perpetuals-scan actions).
import { icon } from "/static/icons.js";
import { helpBtn, initHelpSystem, registerHelpTerms } from "/static/help.js";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const PF_STAGE_LABELS = {
  sync: "Sync Kraken",
  macro: "Market Regime",
  analyze_derivs: "Analyze Positions",
  health: "Health & Swaps",
  ai: "AI Brief",
};

registerHelpTerms({
  equity: {
    title: "Account Value & Open P&L",
    body: "Total Kraken Futures equity (cash collateral plus open profits or losses). Each horizontal bar shows how much that trade adds or subtracts right now.",
    tip: "Click any bar to jump straight to that trade.",
  },
  allocation: {
    title: "Margin Allocation Donut",
    body: "Shows how much of your account cash is locked into each trade versus sitting free on the sidelines.",
    tip: "Keeping free cash high protects against sudden market swings.",
  },
  margin_safety: {
    title: "Margin Usage Gauge",
    body: "Percentage of your equity currently locked as collateral. Green (<50%) is comfortable; Red (>75%) risks forced liquidation.",
    tip: "Avg Lev compares total leveraged position value to your account value.",
  },
  funding: {
    title: "Daily Funding",
    body: "Small fee paid or earned periodically to keep perpetual contract prices aligned with the spot market.",
    tip: "Positive (+€) means you earn daily to hold; negative (−€) means you pay.",
  },
  health: {
    title: "Portfolio Health Ring (0–100)",
    body: "Blends directional fit, stop-loss protection, liquidation cushion, and funding cost into one grade.",
    tip: "72+ Healthy · 55–71 Watch · 38–54 At Risk · <38 Critical.",
  },
  match_budget: {
    title: "Match Budget",
    body: "Copies your live Kraken account value into Remora's sizing Settings so suggested trade sizes match your actual funds.",
  },
  size: {
    title: "Position Size vs. Margin",
    body: "The bold euro figure is your total leveraged size; the blue bar below shows how much of it is your own cash margin.",
    tip: "A 1% price move changes profit or loss by 1% of the bold size.",
  },
  roe: {
    title: "Open P&L & ROE %",
    body: "Euro profit or loss right now and return on your locked margin (ROE).",
    tip: "At 5× leverage, a 5% price move equals 25% ROE.",
  },
  safety: {
    title: "Stop-Loss & Liquidation Cushion",
    body: "Bar width shows how far price can drop/rise against you before Liquidation (0% left wall, 35%+ Safe right). The green SL marker shows your Stop-Loss standing between Now and Liquidation.",
    tip: "Always keep an active Stop-Loss well before the Liquidation wall.",
  },
  pos_health: {
    title: "Setup vs. Safety",
    body: "Setup (Set) scores market trend and model agreement. Safety (Saf) scores stop-loss protection and liquidation distance.",
  },
  radar: {
    title: "4-Axis Health Radar",
    body: "Visual shape across Edge (40%), Safety (25%), Structure (20%), and Funding (15%). A larger polygon means a healthier trade.",
  },
  er: {
    title: "E[R] (Expected Risk-Reward)",
    body: "Average return expected per 1 unit of risk after fees and funding.",
    tip: "Positive (+R) wins on average over time.",
  },
  win_pct: {
    title: "Win %",
    body: "Estimated probability of hitting the Target before the Stop-Loss.",
  },
  safe_lev: {
    title: "Safe Leverage",
    body: "Suggested leverage cap based on recent price volatility so normal swings don't stop you out.",
  },
  ev: {
    title: "EV (Expected Value €)",
    body: "Estimated average euro profit or loss per trade using model sizing.",
    tip: "Positive EV (+) favors taking or holding that direction.",
  },
  margin_locked: {
    title: "Margin Locked",
    body: "Collateral currently tied up in this trade. Freed back into Free Cash as soon as you close.",
  },
  max_loss_sl: {
    title: "Max Loss at Stop",
    body: "Estimated euro loss if your Stop-Loss triggers. Shows Uncapped when no stop order is placed.",
  },
  reduce_only: {
    title: "Reduce-Only (RO) Order",
    body: "Can only shrink or close your open position — it can never accidentally open a reverse trade.",
  },
  macro_g: {
    title: "Macro & Sentiment Gauges",
    body: "VIX measures stock market volatility (>25 is choppy). Fear & Greed measures crypto sentiment (<30 is Fear).",
  },
});

const pstate = {
  inited: false,
  status: null,
  data: null,
  syncing: false,
  analyzing: false,
  stages: {},
  showKeysPanel: false,
  keyMsg: null,
  keyErr: null,
  derivFilter: { kind: "all", q: "" },
  derivSort: { key: "notional", asc: false },
  derivOpen: new Set(),
  orderLog: [],
  showOrdersLog: false,
  _auditSwaps: [],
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
  x == null || isNaN(x) ? "–" : `${x < 0 ? "−" : ""}${Math.abs(x).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d })} €`;
const fmtSignedEur = (x, d = 2) =>
  x == null || isNaN(x) ? "–" : `${x > 0 ? "+" : x < 0 ? "−" : ""}${Math.abs(x).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d })} €`;
const cls = (x) => (x > 0 ? "up" : x < 0 ? "down" : "");
const statusColor = (st) =>
  st === "healthy" ? "var(--up)" : st === "watch" ? "var(--warn)" : st === "at_risk" ? "#fb923c" : "var(--down)";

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
function shortChip(txt, maxLen = 46) {
  const s = String(txt || "").trim();
  return s.length > maxLen ? `${s.slice(0, maxLen - 1)}…` : s;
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
  el.className = "stages stages-5";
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
  portfolioRailLog("Syncing Kraken Futures and scoring positions…");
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
    pstate.keyMsg = `Budget matched (${Object.entries(res.updated || {}).map(([k, v]) => `${k}=${v}€`).join(", ") || "unchanged"}).`;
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
  const futTag = creds.futures_configured
    ? `<span class="up">Connected (${esc(creds.futures_key_hint)})</span>`
    : `<span class="muted">Not linked</span>`;

  containerEl.innerHTML = `
    <div class="pf-keys-box ${compact ? "compact" : ""}">
      <div class="pf-perms-grid">
        <div class="pf-perm-card">
          <b>Track Only (Safest Start)</b>
          Set Kraken <code>General API = Read Only</code> to monitor balances &amp; risk without placing orders.
        </div>
        <div class="pf-perm-card">
          <b>1-Click Stops &amp; Trades</b>
          Set <code>General API = Full Access</code> (Withdrawals OFF), or test safely in <b>Dry-Run</b> via Settings.
        </div>
      </div>
      <form id="pfKeysForm_${compact ? "side" : "main"}" class="pf-connect-grid">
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
    for (const k of ["futures_key", "futures_secret"]) {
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
      await api("/api/portfolio/credentials", { method: "DELETE" });
      pstate.keyMsg = "Disconnected Kraken Futures.";
      pstate.keyErr = null;
      await loadPortfolioStatus();
      await syncPortfolioNow();
      if (onChanged) onChanged();
    })
  );
}

// ---------- UI Badges & Visual SVG Builders ----------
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
    close_rotate: "Exit / Rotate",
    close: h.flip_opportunity ? "Exit / Flip" : "Exit",
  }[act];
  return `<span class="action-pill ${esc(act)}">${esc(compact || h.action_label || act)}</span>`;
}

function renderPnlBarsSvg(positions) {
  if (!positions.length) {
    return `<svg class="pf-bar-svg" viewBox="0 0 240 66">
      <line x1="120" y1="6" x2="120" y2="60" stroke="var(--line-strong)" stroke-dasharray="2 2"/>
      <text x="120" y="37" text-anchor="middle" fill="var(--faint)" font-family="var(--f-mono)" font-size="10.5">Flat — no open trades</text>
    </svg>`;
  }
  const sorted = [...positions].sort((a, b) => Math.abs(b.unrealized_pnl_eur || 0) - Math.abs(a.unrealized_pnl_eur || 0));
  const bars = sorted.slice(0, 3).map((p) => ({
    sym: p.symbol,
    label: p.display || p.symbol,
    pnl: Number(p.unrealized_pnl_eur || 0),
  }));
  if (sorted.length > 3) {
    const restPnl = sorted.slice(3).reduce((acc, p) => acc + Number(p.unrealized_pnl_eur || 0), 0);
    bars.push({ sym: null, label: `+${sorted.length - 3}`, pnl: restPnl });
  }
  const maxAbs = Math.max(15, ...bars.map((b) => Math.abs(b.pnl)));
  const cx = 122;
  const halfW = 70;
  const stepY = bars.length > 3 ? 16 : 20;
  const barH = bars.length > 3 ? 9 : 11;
  let rows = `<line x1="${cx}" y1="3" x2="${cx}" y2="63" stroke="var(--line-strong)" stroke-width="1"/>`;
  bars.forEach((b, idx) => {
    const y = (bars.length === 1 ? 26 : bars.length === 2 ? 14 : 6) + idx * stepY;
    const w = Math.max(4, (Math.abs(b.pnl) / maxAbs) * halfW);
    const isUp = b.pnl >= 0;
    const col = isUp ? "var(--up)" : "var(--down)";
    const bx = isUp ? cx + 1 : cx - w - 1;
    const txtX = isUp ? bx + w + 5 : bx - 5;
    const anchor = isUp ? "start" : "end";
    const jumpAttr = b.sym ? `data-pfjump-sym="${esc(b.sym)}"` : "";
    const pnlTxt = `${b.pnl > 0 ? "+" : b.pnl < 0 ? "−" : ""}${Math.abs(b.pnl).toFixed(0)}€`;
    rows += `<g class="${b.sym ? "pf-bar-click" : ""}" ${jumpAttr}>
      <text x="2" y="${y + barH - 1}" fill="var(--mute)" font-family="var(--f-mono)" font-size="10" font-weight="600">${esc(b.label)}</text>
      <rect x="${bx}" y="${y}" width="${w}" height="${barH}" rx="0" fill="${col}"/>
      <text x="${txtX}" y="${y + barH - 1}" text-anchor="${anchor}" fill="${col}" font-family="var(--f-mono)" font-size="10">${pnlTxt}</text>
    </g>`;
  });
  return `<svg class="pf-bar-svg" viewBox="0 0 240 66">${rows}</svg>`;
}

function renderDonutAndLegendHtml(positions, equityEur, derivAcct) {
  const totalEq = Math.max(1, Number(equityEur || 1));
  const usedTotal = positions.reduce((acc, p) => acc + Math.max(0, Number(p.margin_used_eur || 0)), 0);
  const usedPct = Math.min(100, Math.round((usedTotal / totalEq) * 100));
  const freeEur = Math.max(0, Number(derivAcct.available_margin_eur ?? totalEq - usedTotal));

  const sorted = [...positions]
    .filter((p) => (p.margin_used_eur || 0) > 0.5)
    .sort((a, b) => (b.margin_used_eur || 0) - (a.margin_used_eur || 0));
  const top = sorted.slice(0, 3);
  const items = top.map((p, i) => ({
    sym: p.symbol,
    label: p.display || p.symbol,
    val: Number(p.margin_used_eur || 0),
    col:
      p.side === "short"
        ? ["oklch(0.665 0.195 23)", "oklch(0.58 0.16 23)", "oklch(0.50 0.13 23)"][i]
        : ["oklch(0.71 0.165 153)", "oklch(0.60 0.14 153)", "oklch(0.50 0.11 153)"][i],
  }));
  if (sorted.length > 3) {
    items.push({
      sym: null,
      label: `Other (${sorted.length - 3})`,
      val: sorted.slice(3).reduce((acc, p) => acc + Number(p.margin_used_eur || 0), 0),
      col: "var(--blue)",
    });
  }

  const r = 31;
  const cx = 41;
  const cy = 41;
  const C = 2 * Math.PI * r;
  const denom = Math.max(totalEq, usedTotal + freeEur, 1);
  let offset = 0;
  const segs = items
    .map((it) => {
      const len = (it.val / denom) * C;
      const dash = `${Math.max(2, len - 1.5)} ${C}`;
      const jump = it.sym ? `data-pfjump-sym="${esc(it.sym)}"` : "";
      const s = `<circle class="pf-donut-seg" ${jump} cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${it.col}" stroke-width="7" stroke-dasharray="${dash}" stroke-dashoffset="${-offset}" transform="rotate(-90 ${cx} ${cy})"><title>${esc(it.label)}: ${fmtEur(it.val, 0)}</title></circle>`;
      offset += len;
      return s;
    })
    .join("");

  const donutSvg = `<svg class="pf-donut-svg" viewBox="0 0 82 82">
    <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="var(--panel-3)" stroke-width="7"/>
    ${segs}
    <text x="${cx}" y="${cy - 1}" text-anchor="middle" fill="var(--text)" font-family="var(--f-mono)" font-size="12.5" font-weight="600">${usedPct}%</text>
    <text x="${cx}" y="${cy + 11}" text-anchor="middle" fill="var(--faint)" font-family="var(--f-mono)" font-size="8.5">USED</text>
  </svg>`;

  const legendHtml = `<div class="pf-donut-leg">
    ${items
      .map(
        (it) => `<div class="pf-leg-row" ${it.sym ? `data-pfjump-sym="${esc(it.sym)}"` : ""}>
          <span class="pf-leg-l"><i class="pf-dot-sq" style="background:${it.col}"></i>${esc(it.label)}</span>
          <b>${fmtEur(it.val, 0)}</b>
        </div>`
      )
      .join("")}
    <div class="pf-leg-row">
      <span class="pf-leg-l"><i class="pf-dot-sq" style="background:var(--panel-3)"></i>Free</span>
      <span class="muted">${fmtEur(freeEur, 0)}</span>
    </div>
  </div>`;

  const longEur = Number(derivAcct.long_notional_eur || 0);
  const shortEur = Number(derivAcct.short_notional_eur || 0);
  const gross = longEur + shortEur;
  const longPct = gross > 0 ? Math.round((longEur / gross) * 100) : 0;
  const shortPct = gross > 0 ? 100 - longPct : 0;

  return `<div class="pf-donut-wrap">${donutSvg}${legendHtml}</div>
    <div class="pf-tug-wrap">
      <div class="pf-tug-bar">
        <span class="pf-tug-l" style="width:${longPct}%"></span>
        <span class="pf-tug-s" style="width:${shortPct}%"></span>
      </div>
      <div class="pf-tug-lbl"><span>${longPct}% Long</span><span>${shortPct}% Short</span></div>
    </div>`;
}

function renderSemiGaugeSvg(pct, label, col) {
  const clamped = Math.max(0, Math.min(100, Number(pct || 0)));
  const r = 50;
  const cx = 73;
  const cy = 68;
  const arc = Math.PI * r;
  const fillLen = (clamped / 100) * arc;
  const ang = Math.PI - (clamped / 100) * Math.PI;
  const nx = cx + (r - 6) * Math.cos(ang);
  const ny = cy - (r - 6) * Math.sin(ang);
  return `<svg class="pf-gauge-svg" viewBox="0 0 146 82">
    <path d="M ${cx - r} ${cy} A ${r} ${r} 0 0 1 ${cx + r} ${cy}" fill="none" stroke="var(--panel-3)" stroke-width="5.5" stroke-linecap="butt"/>
    <path d="M ${cx - r} ${cy} A ${r} ${r} 0 0 1 ${cx + r} ${cy}" fill="none" stroke="${col}" stroke-width="5.5" stroke-linecap="butt" stroke-dasharray="${fillLen.toFixed(2)} ${(arc * 2).toFixed(2)}"/>
    <line x1="${cx}" y1="${cy}" x2="${nx.toFixed(1)}" y2="${ny.toFixed(1)}" stroke="var(--text)" stroke-width="1.5" stroke-linecap="butt"/>
    <circle cx="${cx}" cy="${cy}" r="3" fill="${col}"/>
    <text x="${cx}" y="${cy - 14}" text-anchor="middle" fill="var(--text)" font-family="var(--f-mono)" font-size="16.5" font-weight="600">${Math.round(clamped)}%</text>
    <text x="${cx}" y="${cy + 10}" text-anchor="middle" fill="var(--faint)" font-family="var(--f-mono)" font-size="9">${esc(label)}</text>
  </svg>`;
}

function renderRingSvg(score, status, size = 78) {
  const val = Math.max(0, Math.min(100, Math.round(Number(score || 0))));
  const sw = size > 50 ? 4 : 2.8;
  const r = size / 2 - sw - (size > 50 ? 5 : 2);
  const cx = size / 2;
  const cy = size / 2;
  const C = 2 * Math.PI * r;
  const col = statusColor(status);
  const dash = `${((val / 100) * C).toFixed(2)} ${C.toFixed(2)}`;
  const fs = size > 50 ? 17 : 10;
  let ticks = "";
  if (size > 50) {
    for (let a = 0; a < 360; a += 30) {
      const rad = (a * Math.PI) / 180;
      const x1 = cx + Math.cos(rad) * (r + 3.5);
      const y1 = cy + Math.sin(rad) * (r + 3.5);
      const x2 = cx + Math.cos(rad) * (r + 5.8);
      const y2 = cy + Math.sin(rad) * (r + 5.8);
      ticks += `<line x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" stroke="var(--line-strong)" stroke-width="1"/>`;
    }
  }
  return `<svg width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" style="flex-shrink:0">
    ${ticks}
    <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="var(--panel-3)" stroke-width="${sw}"/>
    <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${col}" stroke-width="${sw}" stroke-linecap="butt" stroke-dasharray="${dash}" transform="rotate(-90 ${cx} ${cy})"/>
    <text x="${cx}" y="${cy + fs * 0.35}" text-anchor="middle" fill="var(--text)" font-family="var(--f-mono)" font-size="${fs}" font-weight="600">${val}</text>
  </svg>`;
}

function renderMacroMiniGauge(val, max, label, col) {
  const num = Number(val);
  const clamped = isNaN(num) ? 0 : Math.min(1, Math.max(0, num / max));
  const r = 34;
  const cx = 46;
  const cy = 44;
  const arc = Math.PI * r;
  return `<div class="pf-macro-g">
    <svg viewBox="0 0 92 52">
      <path d="M ${cx - r} ${cy} A ${r} ${r} 0 0 1 ${cx + r} ${cy}" fill="none" stroke="var(--panel-3)" stroke-width="4" stroke-linecap="butt"/>
      <path d="M ${cx - r} ${cy} A ${r} ${r} 0 0 1 ${cx + r} ${cy}" fill="none" stroke="${col}" stroke-width="4" stroke-linecap="butt" stroke-dasharray="${(clamped * arc).toFixed(2)} ${(arc * 2).toFixed(2)}"/>
      <text x="${cx}" y="${cy - 4}" text-anchor="middle" fill="var(--text)" font-family="var(--f-mono)" font-size="13" font-weight="600">${isNaN(num) ? "–" : num.toFixed(max === 100 ? 0 : 1)}</text>
    </svg>
    <div class="lbl">${esc(label)}</div>
  </div>`;
}

// ---------- Table Row Inline Graphs ----------
function renderSparklineSvg(p) {
  const raw = p.analysis?.chart_4h || p.analysis?.chart_1d || [];
  const W = 76;
  const H = 26;
  const isUp = (p.unrealized_pnl_eur ?? p.price_change_pct ?? 0) >= 0;
  const col = isUp ? "var(--up)" : "var(--down)";

  if (raw.length >= 4) {
    const closes = raw.slice(-24).map((d) => Number(d[4]));
    const allV = p.entry_price > 0 ? [...closes, p.entry_price] : closes;
    const lo = Math.min(...allV);
    const hi = Math.max(...allV);
    const span = hi - lo || lo * 0.01 || 1;
    const pts = closes
      .map((v, i) => `${((i / (closes.length - 1)) * (W - 4) + 2).toFixed(1)},${(H - 3 - ((v - lo) / span) * (H - 6)).toFixed(1)}`)
      .join(" ");
    const ey = p.entry_price > 0 ? (H - 3 - ((p.entry_price - lo) / span) * (H - 6)).toFixed(1) : null;
    return `<svg class="pf-spark" viewBox="0 0 ${W} ${H}">
      ${ey != null ? `<line x1="0" x2="${W}" y1="${ey}" y2="${ey}" stroke="var(--faint)" stroke-width="1" stroke-dasharray="2 2"/>` : ""}
      <polyline points="${pts}" fill="none" stroke="${col}" stroke-width="1.25" stroke-linecap="butt" stroke-linejoin="miter"/>
    </svg>`;
  }

  // Fallback 2-point Entry -> Mark visual slope before deep analysis runs
  const ent = Number(p.entry_price || p.mark_price || 1);
  const mrk = Number(p.mark_price || ent);
  const y1 = mrk >= ent ? 20 : 6;
  const y2 = mrk >= ent ? 6 : 20;
  return `<svg class="pf-spark" viewBox="0 0 ${W} ${H}">
    <line x1="4" x2="${W - 4}" y1="${y1}" y2="${y1}" stroke="var(--faint)" stroke-width="1" stroke-dasharray="2 2"/>
    <line x1="6" x2="${W - 6}" y1="${y1}" y2="${y2}" stroke="${col}" stroke-width="1.35" stroke-linecap="butt"/>
    <circle cx="${W - 6}" cy="${y2}" r="2" fill="${col}"/>
  </svg>`;
}

function renderSafetyCellHtml(p) {
  const distLiq = p.dist_to_liq_pct != null ? Number(p.dist_to_liq_pct) : null;
  const distStop = p.dist_to_stop_pct != null ? Number(p.dist_to_stop_pct) : null;
  const liqCls = distLiq == null ? "muted" : distLiq < 10 ? "down" : distLiq < 18 ? "warn-t" : "up";
  const barCol = distLiq == null ? "var(--faint)" : distLiq < 10 ? "var(--down)" : distLiq < 18 ? "var(--warn)" : "var(--up)";

  const maxScale = 35; // 0% (Liq) -> 35%+ (Safe)
  const fillPct = distLiq != null ? Math.min(100, Math.max(5, (distLiq / maxScale) * 100)) : 0;

  let slTickHtml = "";
  let slBeforeLiq = true;
  if (p.has_stop_loss && distLiq != null && distStop != null) {
    const slFromLiq = distLiq - distStop;
    slBeforeLiq = slFromLiq > 0;
    const slPct = Math.max(4, Math.min(fillPct - 3, (Math.max(0, slFromLiq) / maxScale) * 100));
    slTickHtml = `<span class="pf-sg-sl ${slBeforeLiq ? "" : "bad"}" style="left:${slPct.toFixed(0)}%"></span>`;
  }

  const tipParts = [
    distLiq != null ? `Liquidation: ${fmtPx(p.est_liquidation)} (${distLiq.toFixed(1)}% cushion)` : "Liquidation unknown",
    p.has_stop_loss
      ? `Stop-Loss: ${fmtPx(p.stop_loss_price)} (${distStop != null ? `${distStop.toFixed(1)}% away` : "active"}${!slBeforeLiq ? " — past liquidation!" : ""})`
      : "No Stop-Loss set on Kraken",
    `Current: ${fmtPx(p.mark_price)}`,
  ];

  return `<div class="pf-safety-cell" title="${esc(tipParts.join(" · "))}">
    <div class="pf-safety-top">
      ${p.has_stop_loss ? `<b class="up">SL ${fmtPx(p.stop_loss_price)}</b>` : `<b class="down">No Stop</b>`}
      <span class="${liqCls}">${distLiq != null ? `${distLiq.toFixed(1)}% to liq` : "–"}</span>
    </div>
    <div class="pf-sg-track">
      <span class="pf-sg-liq"></span>
      ${distLiq != null ? `<span class="pf-sg-fill" style="width:${fillPct.toFixed(0)}%;background:${barCol}"></span>` : ""}
      ${slTickHtml}
    </div>
    <div class="pf-sg-axis">
      <span class="warn-t">Liq</span>
      ${p.has_stop_loss ? `<span class="${slBeforeLiq ? "up" : "down"}">SL</span>` : `<span class="down">No SL</span>`}
      <span class="muted">Safe</span>
    </div>
  </div>`;
}

// ---------- Main Render ----------
function renderPortfolio() {
  const root = $("#portfolioView");
  if (!root) return;
  const d = pstate.data;
  const creds = d?.credentials || pstate.status?.credentials || {};

  if (!creds.futures_configured && !d?.connected) {
    root.innerHTML = `
      <div class="pf-shell">
        <section class="card pf-toolbar">
          <div class="pf-toolbar-left">
            <h1>Connect Kraken Futures</h1>
            <span class="arch-pill">First-time setup</span>
          </div>
        </section>
        <section class="card pf-keys-panel" id="pfSetupSlot"></section>
      </div>
    `;
    renderKrakenKeysControls($("#pfSetupSlot"));
    return;
  }

  if (!d || (!d.connected && creds.futures_configured)) {
    root.innerHTML = `
      <div class="pf-shell">
        <section class="card pf-toolbar">
          <div class="pf-toolbar-left">
            <h1>Portfolio</h1>
            <span class="mini muted">${pstate.syncing ? "Syncing Kraken Futures…" : "Ready to sync Kraken Futures"}</span>
          </div>
          <div class="pf-toolbar-right">
            <button type="button" class="scan" id="pfSyncNowBtn">${icon("refresh")}Sync</button>
            <button type="button" class="ghost" id="pfToggleKeysBtn">${icon("gear")}API Keys</button>
          </div>
        </section>
        ${pstate.showKeysPanel ? `<section class="card pf-keys-panel" id="pfKeysDrawerSlot"></section>` : ""}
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
  const deriv = d.derivatives || {};
  const derivAcct = deriv.account || {};
  const positions = deriv.positions || [];
  const audit = d.audit || {};
  const cs = d.crash_scans || {};
  const counts = audit.action_counts || {};
  const venueErrs = Object.entries(d.venue_errors || {});
  const allWarnings = deriv.warnings || [];
  const hasBasicOnly = positions.some((p) => p.analysis_depth === "basic");

  const stamp = comb.analyzed_at
    ? `Analyzed ${ago(comb.analyzed_at)}`
    : comb.synced_at
      ? `${hasBasicOnly ? "Quick sync · " : ""}${ago(comb.synced_at)}`
      : "";

  const eqEur = Number(comb.total_value_eur || 0);
  const pnlEur = Number(comb.total_unrealized_pnl_eur || 0);
  const pnlPct = comb.total_unrealized_pnl_pct;
  const marginPct = Number(derivAcct.margin_utilization_pct || 0);
  const gaugeCol = marginPct >= 75 ? "var(--down)" : marginPct >= 50 ? "var(--warn)" : "var(--up)";

  const healthyN = positions.filter((p) => (p.health?.health_status || "") === "healthy").length;
  const watchN = positions.filter((p) => (p.health?.health_status || "") === "watch").length;
  const riskN = positions.filter((p) => ["at_risk", "critical"].includes(p.health?.health_status || "")).length;
  const posCount = Math.max(1, positions.length);
  const hScore = Number(comb.overall_health_score || 0);
  const hStatus = comb.overall_health_status || (positions.length ? "watch" : "healthy");
  const hLbl = { healthy: "Healthy", watch: "Watch", at_risk: "At Risk", critical: "Critical" }[hStatus] || "Watch";

  const crashScanBanner = !cs.perp_count
    ? `<div class="pf-scan-banner">
        <span>Run the Perpetuals scan to unlock directional scores and swap upgrades.</span>
        <button type="button" class="mini-btn act-primary" data-run-crash="perps">Scan Perpetuals</button>
      </div>`
    : "";

  const visGridHtml = `
    <section class="pf-vis-grid">
      <div class="pf-vis-card">
        <div class="pf-vis-head"><span class="lbl">Equity &amp; Open P&amp;L ${helpBtn("equity")}</span></div>
        <div class="pf-vis-big">
          <span>${fmtEur(eqEur, eqEur >= 100 ? 0 : 2)}</span>
          ${positions.length ? `<span class="${pnlEur >= 0 ? "pf-pill-up" : "pf-pill-down"}">${fmtSignedEur(pnlEur, 0)}${pnlPct != null ? ` (${fmtPct(pnlPct, 1, true)})` : ""}</span>` : `<span class="mini muted">Flat</span>`}
        </div>
        ${renderPnlBarsSvg(positions)}
      </div>

      <div class="pf-vis-card">
        <div class="pf-vis-head"><span class="lbl">Margin Allocation ${helpBtn("allocation")}</span></div>
        ${renderDonutAndLegendHtml(positions, eqEur, derivAcct)}
      </div>

      <div class="pf-vis-card">
        <div class="pf-vis-head"><span class="lbl">Margin Safety ${helpBtn("margin_safety")}</span></div>
        ${renderSemiGaugeSvg(marginPct, "margin used", gaugeCol)}
        <div class="pf-chip-row">
          <span class="pf-stat-chip"><b>${fmtNum(derivAcct.account_leverage, 1)}×</b> Avg Lev</span>
          <span class="pf-stat-chip"><b class="${cls(derivAcct.est_daily_funding_eur)}">${fmtSignedEur(derivAcct.est_daily_funding_eur, 2)}</b>/d ${helpBtn("funding")}</span>
        </div>
      </div>

      <div class="pf-vis-card">
        <div class="pf-vis-head">
          <span class="lbl">Portfolio Health ${helpBtn("health")}</span>
          <span class="health-badge ${esc(hStatus)}">${esc(hLbl)}</span>
        </div>
        <div class="pf-ring-wrap">${renderRingSvg(hScore, hStatus, 78)}</div>
        <div>
          <div class="pf-dist-bar">
            ${!positions.length
              ? `<span style="width:100%;background:var(--up)"></span>`
              : `<span style="width:${(healthyN / posCount) * 100}%;background:var(--up)"></span>
                 <span style="width:${(watchN / posCount) * 100}%;background:var(--warn)"></span>
                 <span style="width:${(riskN / posCount) * 100}%;background:var(--down)"></span>`}
          </div>
          <div class="pf-dist-pills">
            ${!positions.length
              ? `<span class="pf-stat-chip">Ready</span>`
              : `${healthyN ? `<span class="pf-stat-chip"><b class="up">${healthyN}</b> Healthy</span>` : ""}
                 ${watchN ? `<span class="pf-stat-chip"><b class="warn-t">${watchN}</b> Watch</span>` : ""}
                 ${riskN ? `<span class="pf-stat-chip"><b class="down">${riskN}</b> Risk</span>` : ""}
                 ${counts.missing_stops ? `<span class="pf-stat-chip"><b class="warn-t">${counts.missing_stops}</b> No SL</span>` : ""}`}
          </div>
        </div>
      </div>
    </section>
  `;

  root.innerHTML = `
    <div class="pf-shell">
      <section class="card pf-toolbar">
        <div class="pf-toolbar-left">
          <h1>Portfolio</h1>
          <span class="pf-conn-dot ${comb.futures_connected ? "on" : ""}"><i></i>Kraken</span>
          ${stamp ? `<span class="mini muted">${esc(stamp)}</span>` : ""}
        </div>
        <div class="pf-toolbar-right">
          <button type="button" class="ghost" id="pfSyncBtn">${pstate.syncing ? "Syncing…" : `${icon("refresh")}Refresh`}</button>
          <button type="button" class="scan ${pstate.analyzing ? "running" : ""}" id="pfAnalyzeBtn"><span class="scan-label">${pstate.analyzing ? "Cancel" : "Analyze"}</span></button>
          <span class="pf-btn-wrap">
            <button type="button" class="ghost" id="pfSyncCapBtn">Match Budget</button>
            ${helpBtn("match_budget")}
          </span>
          <button type="button" class="ghost" id="pfKeysBtn">${icon("gear")}API Keys</button>
        </div>
      </section>

      ${venueErrs.length ? `<div class="wb-err">${venueErrs.map(([v, msg]) => `<b>${esc(v)}:</b> ${esc(msg)}`).join("<br>")}</div>` : ""}
      ${allWarnings.length ? `<div class="wk-note warn-t">${allWarnings.slice(0, 2).map(esc).join(" · ")}</div>` : ""}
      ${pstate.keyMsg ? `<div class="wk-note up">${esc(pstate.keyMsg)}</div>` : ""}
      ${pstate.keyErr ? `<div class="wk-note down">${esc(pstate.keyErr)}</div>` : ""}
      ${crashScanBanner}

      ${pstate.showKeysPanel ? `<section class="card pf-keys-panel" id="pfKeysDrawerSlot"></section>` : ""}

      ${visGridHtml}
      ${renderAlertsStripHtml(d)}
      <section class="board" id="pfDerivsBoard" ${!comb.futures_connected ? "hidden" : ""}></section>
      ${renderInsightsHtml(d)}
      ${renderOrdersLogHtml()}
    </div>
  `;

  if (pstate.showKeysPanel) renderKrakenKeysControls($("#pfKeysDrawerSlot"));
  bindHeroEvents(root);
  if (comb.futures_connected) renderDerivsBoard();
}

function renderAlertsStripHtml(d) {
  const alerts = d.audit?.alerts || [];
  if (!alerts.length) return "";
  return `<div class="pf-alert-strip">${alerts
    .slice(0, 3)
    .map((a) => {
      const isMissingStops = a.venue === "derivatives" && String(a.title || "").toLowerCase().includes("without a stop");
      const firstSym = String(a.symbol || "").split(",")[0].trim();
      const hasSingleSym = Boolean(a.symbol && a.symbol !== "MARGIN" && !a.symbol.includes(",") && a.venue === "derivatives");
      return `<div class="pf-alert-row sev-${esc(a.severity)}">
        <div class="pf-alert-msg">
          ${icon("warn")}
          <b>${esc(a.title)}</b>
        </div>
        <div class="pf-alert-cta">
          ${isMissingStops ? `<button type="button" class="mini-btn act-primary" data-pf-protect-all="1">${icon("bolt")}Add All Stops</button>` : ""}
          ${hasSingleSym ? `<button type="button" class="mini-btn" data-pf-open-sym="${esc(firstSym)}" data-pf-open-venue="${esc(a.venue)}">Review</button>` : ""}
        </div>
      </div>`;
    })
    .join("")}</div>`;
}

function renderInsightsHtml(d) {
  const audit = d.audit || {};
  const rawSwaps = audit.top_swaps || [];
  const ai = d.ai_brief;
  const macro = d.macro || {};

  const prio = { close: 0, close_rotate: 1, rotate: 2, reduce: 3, trim: 4, set_stop: 5 };
  const swaps = [...rawSwaps].sort((a, b) => (prio[a.current_action] ?? 9) - (prio[b.current_action] ?? 9)).slice(0, 3);
  pstate._auditSwaps = swaps;

  if (!ai && !swaps.length) return "";

  const vixVal = macro.vix?.close;
  const fngVal = macro.fng?.value;
  const hasGauges = vixVal != null || fngVal != null;
  const vixCol = vixVal >= 30 ? "var(--down)" : vixVal >= 22 ? "var(--warn)" : "var(--up)";
  const fngCol = fngVal <= 25 ? "var(--down)" : fngVal >= 70 ? "var(--up)" : "var(--warn)";

  const aiHtml = ai
    ? `<details class="pf-ai-fold">
        <summary>
          <span class="pf-ai-sum-left">${icon("spark")} <b>AI Brief</b> · ${esc(ai.headline || ai.overall_verdict)}</span>
          <span class="pf-ai-sum-right"><span class="arch-pill">${esc((ai.overall_verdict || "").replace(/_/g, " "))}</span>${icon("chevron")}</span>
        </summary>
        <div class="pf-ai-body">
          <div class="pf-ai-text">
            ${(ai.top_actions || []).length ? `<ul>${ai.top_actions.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : `<p>${esc(ai.executive_summary || "")}</p>`}
            ${ai.macro_risk_note ? `<div class="mini muted" style="margin-top:6px">${esc(ai.macro_risk_note)}</div>` : ""}
          </div>
          ${hasGauges ? `<div class="pf-macro-gauges">
            ${vixVal != null ? renderMacroMiniGauge(vixVal, 50, `VIX Volatility`, vixCol) : ""}
            ${fngVal != null ? renderMacroMiniGauge(fngVal, 100, `Fear & Greed`, fngCol) : ""}
            <span style="align-self:start">${helpBtn("macro_g")}</span>
          </div>` : ""}
        </div>
      </details>`
    : "";

  const oppsHtml = swaps.length
    ? `<section class="card pf-opp-sec">
        <div class="pf-subhead"><h3>Better Swaps</h3><span class="mini muted">From Perpetuals scan</span></div>
        <div class="pf-opp-list">
          ${swaps
            .map((sw, idx) => {
              const rep = sw.replacement || {};
              const repSym = rep.display || rep.symbol;
              const curSc = Math.round(Number(sw.current_health ?? 40));
              const repSc = Math.round(Number(rep.score ?? 75));
              const delta = repSc - curSc;
              return `<div class="pf-opp-row">
                <div class="pf-opp-main">
                  <b>${esc(sw.current_display)}</b>
                  ${sw.current_side ? `<span class="side ${esc(sw.current_side)}">${esc(sw.current_side[0]).toUpperCase()}</span>` : ""}
                  <span class="muted">→</span>
                  <b class="up">${esc(repSym)}</b>
                  ${rep.side ? `<span class="side ${esc(rep.side)}">${esc(rep.side[0]).toUpperCase()}</span>` : ""}
                  ${rep.match_type ? `<span class="arch-pill">${esc(rep.match_type)}</span>` : ""}
                </div>
                <div class="pf-sb-row">
                  <span class="${curSc < 55 ? "down" : "warn-t"}">${curSc}</span>
                  <div class="pf-sb-track"><i style="width:${Math.min(100, repSc)}%;background:linear-gradient(90deg,var(--down) ${Math.round((curSc / Math.max(1, repSc)) * 100)}%,var(--up) ${Math.round((curSc / Math.max(1, repSc)) * 100)}%)"></i></div>
                  <b class="up">${repSc} (${delta >= 0 ? "+" : ""}${delta})</b>
                </div>
                <span class="mini">EV <b class="${cls(rep.ev_eur)}">${fmtSignedEur(rep.ev_eur)}</b> ${helpBtn("ev")}</span>
                <div class="pf-opp-acts">
                  <button type="button" class="mini-btn act-primary" data-pf-qswap="${idx}">Swap</button>
                  <button type="button" class="mini-btn" data-pf-mswap="${idx}">Chart</button>
                  <button type="button" class="mini-btn" data-inspect-crash="${esc(rep.symbol)}" title="Inspect in Perpetuals">${icon("arrowUpRight")}</button>
                </div>
              </div>`;
            })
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
        <tr><th>Time</th><th>Mode</th><th>Symbol</th><th>Action</th><th>Side</th><th class="num">Size</th><th class="num">Price</th><th>Status</th><th>Detail</th></tr>
        ${rows.map((o) => `<tr>
          <td class="mini">${o.ts ? new Date(o.ts * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "–"}</td>
          <td><span class="arch-pill">${o.dry_run ? "DRY" : "LIVE"}</span></td>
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

// ---------- Derivatives Positions Table & Visual Detail ----------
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
    const va = val(a);
    const vb = val(b);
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
  const maxPnlAbs = Math.max(10, ...all.map((p) => Math.abs(p.unrealized_pnl_eur || 0)));

  board.innerHTML = `
    <div class="filters pf-board-head">
      <b>Open Positions</b>
      <div class="chips" data-dfilter="kind">
        <button data-v="all" class="${pstate.derivFilter.kind === "all" ? "on" : ""}">All (${all.length})</button>
        <button data-v="action" class="${pstate.derivFilter.kind === "action" ? "on" : ""}">Action (${all.filter((p) => (p.health?.action || "hold") !== "hold").length})</button>
        <button data-v="long" class="${pstate.derivFilter.kind === "long" ? "on" : ""}">Long (${all.filter((p) => p.side === "long").length})</button>
        <button data-v="short" class="${pstate.derivFilter.kind === "short" ? "on" : ""}">Short (${all.filter((p) => p.side === "short").length})</button>
        <button data-v="nostop" class="${pstate.derivFilter.kind === "nostop" ? "on" : ""}">No SL (${all.filter((p) => !p.has_stop_loss).length})</button>
      </div>
      <input type="search" id="pfDerivSearch" placeholder="Search…" value="${esc(pstate.derivFilter.q)}" autocomplete="off" />
      <div class="count">${rows.length}/${all.length}</div>
    </div>
    <div class="table-wrap">
      <table class="grid pf-grid" id="pfDerivGrid">
        <thead>
          <tr>
            <th data-dsort="display">Position</th>
            <th>4H Trend</th>
            <th data-dsort="notional" class="num">Size ${helpBtn("size")}</th>
            <th data-dsort="pnl" class="num">P&amp;L ${helpBtn("roe")}</th>
            <th data-dsort="liq" class="num">Safety ${helpBtn("safety")}</th>
            <th data-dsort="health" class="num">Health ${helpBtn("pos_health")}</th>
            <th>Action</th>
          </tr>
        </thead>
        <tbody id="pfDerivRows">${rows.map((p) => derivRowHtml(p, maxPnlAbs)).join("")}</tbody>
      </table>
      ${!all.length ? `<div class="empty"><h2>No open positions</h2><p>${fmtEur(pstate.data?.derivatives?.account?.available_margin_eur || 0)} free margin ready to deploy.</p></div>` : ""}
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
      executeSwapAction(rq.dataset.repFsym, rq.dataset.repQswap, rq.dataset.repSide || "long", false);
      return;
    }
    const rm = e.target.closest("[data-rep-mswap]");
    if (rm) {
      e.stopPropagation();
      executeSwapAction(rm.dataset.repFsym, rm.dataset.repMswap, rm.dataset.repSide || "long", true);
      return;
    }
    const cn = e.target.closest("[data-pf-cancel]");
    if (cn) {
      e.stopPropagation();
      cancelKrakenOrder(cn.dataset.oid, cn.dataset.osym);
      return;
    }
    const inspect = e.target.closest("[data-inspect-crash]");
    if (inspect) {
      e.stopPropagation();
      pstate.callbacks.onInspectInCrash?.(inspect.dataset.inspectCrash);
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
    if (pstate.derivOpen.has(p.symbol) && (p.analysis?.chart_4h?.length || p.analysis?.chart_1d?.length)) {
      drawPortfolioPerpChart(`pfDChart_${p.symbol}`, p);
    }
  });
}

function derivRowHtml(p, maxPnlAbs) {
  const h = p.health || {};
  const isOpen = pstate.derivOpen.has(p.symbol);
  const quickSlBtn = !p.has_stop_loss && h.recommended_stop
    ? `<button type="button" class="mini-btn act-primary" data-dquick="sl" data-sym="${esc(p.symbol)}" title="Add suggested stop-loss (${fmtPx(h.recommended_stop)})">+SL</button>`
    : "";

  const mgnShare = p.notional_eur > 0 ? Math.min(100, Math.max(6, Math.round(((p.margin_used_eur || 0) / p.notional_eur) * 100))) : 0;
  const pnlW = Math.min(100, Math.max(8, Math.round((Math.abs(p.unrealized_pnl_eur || 0) / maxPnlAbs) * 100)));
  const setSc = Math.round(h.thesis_score ?? 50);
  const safSc = Math.round(h.execution_score ?? 50);

  return `<tr class="row ${isOpen ? "open" : ""}" data-dsym="${esc(p.symbol)}">
    <td>
      <div class="pf-pos-cell" title="${esc(p.symbol)} · ${esc(p.name)} · Entry ${fmtPx(p.entry_price)} → Now ${fmtPx(p.mark_price)}">
        <b>${esc(p.display)}</b>
        <span class="side ${p.side}">${p.side.toUpperCase()}</span>
        <span class="muted">${p.leverage}×</span>
      </div>
    </td>
    <td>${renderSparklineSvg(p)}</td>
    <td class="num">
      <div class="pf-cell-stack">
        <b>${fmtEur(p.notional_eur, 0)}</b>
        <div class="pf-micro-bar"><i style="width:${mgnShare}%;background:var(--blue)"></i></div>
        <span class="exp-pct">${fmtEur(p.margin_used_eur, 0)} mgn</span>
      </div>
    </td>
    <td class="num ${cls(p.unrealized_pnl_eur)}">
      <div class="pf-cell-stack">
        <b>${fmtSignedEur(p.unrealized_pnl_eur)}</b>
        <div class="pf-micro-bar"><i style="width:${pnlW}%;background:${(p.unrealized_pnl_eur || 0) >= 0 ? "var(--up)" : "var(--down)"}"></i></div>
        <span class="exp-pct">${fmtPct(p.roe_pct, 1, true)}</span>
      </div>
    </td>
    <td class="num">${renderSafetyCellHtml(p)}</td>
    <td class="num">
      <div class="pf-h-cell">
        ${renderRingSvg(h.health_score ?? 50, h.health_status || "watch", 30)}
        <div class="pf-h-bars">
          <div class="pf-hb-row"><span>Set</span><span class="pf-hb-track"><i style="width:${setSc}%;background:${setSc >= 60 ? "var(--up)" : "var(--down)"}"></i></span><span>${setSc}</span></div>
          <div class="pf-hb-row"><span>Saf</span><span class="pf-hb-track"><i style="width:${safSc}%;background:${safSc >= 60 ? "var(--up)" : "var(--warn)"}"></i></span><span>${safSc}</span></div>
        </div>
      </div>
    </td>
    <td>
      <div class="pf-row-acts">
        ${actionPillHtml(h)}
        <div class="pf-row-btns">
          ${quickSlBtn}
          <button type="button" class="mini-btn" data-dmodal="protect" data-sym="${esc(p.symbol)}">Trade</button>
          <span class="pf-chev-ind">${icon("chevron")}</span>
        </div>
      </div>
    </td>
  </tr>
  <tr class="detail"><td colspan="7"><div class="expander ${isOpen ? "open" : ""}"><div>${isOpen ? derivDetailHtml(p) : ""}</div></div></td></tr>`;
}

// ---------- Visual-First Expanded Drawer ----------
function renderRadarSvg(h) {
  const ss = h.sub_scores || {};
  const cx = 110;
  const cy = 87;
  const maxR = 54;
  const rCol = statusColor(h.health_status || "watch");
  const axes = [
    { lbl: "Edge", val: Math.round(ss.edge_alignment ?? 50), dx: 0, dy: -1, lx: cx, ly: cy - maxR - 12, anchor: "middle" },
    { lbl: "Safety", val: Math.round(ss.risk_safety ?? 50), dx: 1, dy: 0, lx: cx + maxR + 8, ly: cy + 3, anchor: "start" },
    { lbl: "Struct", val: Math.round(ss.market_structure ?? 50), dx: 0, dy: 1, lx: cx, ly: cy + maxR + 17, anchor: "middle" },
    { lbl: "Fund", val: Math.round(ss.carry_health ?? 50), dx: -1, dy: 0, lx: cx - maxR - 8, ly: cy + 3, anchor: "end" },
  ];
  const rings = [25, 50, 75, 100]
    .map((v) => {
      const rr = (v / 100) * maxR;
      return `<polygon points="${cx},${cy - rr} ${cx + rr},${cy} ${cx},${cy + rr} ${cx - rr},${cy}" fill="none" stroke="var(--line-soft)" stroke-width="1"/>`;
    })
    .join("");
  const cross = `<line x1="${cx}" y1="${cy - maxR}" x2="${cx}" y2="${cy + maxR}" stroke="var(--line)"/><line x1="${cx - maxR}" y1="${cy}" x2="${cx + maxR}" y2="${cy}" stroke="var(--line)"/>`;
  const polyPts = axes.map((a) => `${(cx + a.dx * (a.val / 100) * maxR).toFixed(1)},${(cy + a.dy * (a.val / 100) * maxR).toFixed(1)}`).join(" ");
  const dots = axes.map((a) => `<circle cx="${(cx + a.dx * (a.val / 100) * maxR).toFixed(1)}" cy="${(cy + a.dy * (a.val / 100) * maxR).toFixed(1)}" r="2.2" fill="${rCol}"/>`).join("");
  const labels = axes
    .map((a) => `<text x="${a.lx}" y="${a.ly}" text-anchor="${a.anchor}" fill="var(--mute)" font-family="var(--f-mono)" font-size="10" font-weight="500">${a.lbl} <tspan fill="${rCol}" font-weight="600">${a.val}</tspan></text>`)
    .join("");

  return `<svg class="pf-radar-svg" viewBox="0 0 220 174">
    ${rings}${cross}
    <polygon points="${polyPts}" fill="${rCol}" fill-opacity="0.2" stroke="${rCol}" stroke-width="1.35" stroke-linejoin="miter"/>
    ${dots}${labels}
  </svg>`;
}

function renderPriceMapFallback(p, h) {
  const stopVal = p.stop_loss_price || h.recommended_stop;
  const tpVal = p.take_profit_price || h.recommended_target;
  const pts = [
    p.est_liquidation > 0 ? { lbl: "Liq", val: p.est_liquidation, col: "var(--warn)", pos: "bot" } : null,
    stopVal > 0 ? { lbl: p.has_stop_loss ? "SL" : "Rec SL", val: stopVal, col: "var(--down)", pos: "top" } : null,
    p.entry_price > 0 ? { lbl: "Entry", val: p.entry_price, col: "#6ea8fe", pos: "bot" } : null,
    p.mark_price > 0 ? { lbl: "Now", val: p.mark_price, col: "var(--text)", pos: "top" } : null,
    tpVal > 0 ? { lbl: "Target", val: tpVal, col: "var(--up)", pos: "bot" } : null,
  ].filter(Boolean);
  if (pts.length < 2) return "";
  const minV = Math.min(...pts.map((x) => x.val));
  const maxV = Math.max(...pts.map((x) => x.val));
  const span = maxV - minV || 1;
  const pct = (v) => 6 + ((v - minV) / span) * 88;
  return `<div class="pf-chart-card">
    <div class="pf-chart-top"><b>${esc(p.display)} Price Map</b><span>Run Analyze for 4H candles</span></div>
    <div class="pf-gauge-bar">
      ${pts
        .map(
          (pt) => `<div class="pf-gauge-pin" style="left:${pct(pt.val).toFixed(1)}%">
            <span class="pf-gauge-dot" style="background:${pt.col}"></span>
            <span class="pf-gauge-lbl ${pt.pos}" style="color:${pt.col}">${pt.lbl} ${fmtPx(pt.val)}</span>
          </div>`
        )
        .join("")}
    </div>
  </div>`;
}

function renderOrderLabel(o) {
  const t = String(o.order_type || "").toLowerCase();
  const base = t.includes("take_profit") ? "Take-Profit" : t.includes("stp") || t.includes("stop") ? "Stop-Loss" : o.order_type || "Order";
  return `${base}${o.reduce_only ? " (RO)" : ""}`;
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
    !p.has_stop_loss && h.recommended_stop ? `<button type="button" class="mini-btn act-primary" data-dquick="sl" data-sym="${esc(p.symbol)}">${icon("bolt")}+ Stop ${fmtPx(h.recommended_stop)}</button>` : "",
    p.has_stop_loss && !p.take_profit_price && h.recommended_target ? `<button type="button" class="mini-btn act-primary" data-dquick="sl_tp" data-sym="${esc(p.symbol)}">${icon("bolt")}+ Target ${fmtPx(h.recommended_target)}</button>` : "",
    canBe ? `<button type="button" class="mini-btn" data-dquick="be" data-sym="${esc(p.symbol)}">Breakeven</button>` : "",
    h.action === "reduce" ? `<button type="button" class="mini-btn" data-dquick="reduce35" data-sym="${esc(p.symbol)}">Reduce 35%</button>` : "",
    `<button type="button" class="mini-btn" data-dmodal="protect" data-sym="${esc(p.symbol)}">Chart &amp; Orders</button>`,
    h.flip_opportunity && op
      ? `<button type="button" class="mini-btn act-danger" data-dmodal="flip" data-sym="${esc(p.symbol)}">Close / Flip</button>`
      : `<button type="button" class="mini-btn act-danger" data-dmodal="close_reduce" data-sym="${esc(p.symbol)}">Close…</button>`,
    `<button type="button" class="mini-btn" data-inspect-crash="${esc(p.symbol)}" title="Open in Perpetuals">Perpetuals ${icon("arrowUpRight")}</button>`,
  ].filter(Boolean).join("");

  const pros = (h.reasons_to_hold || []).slice(0, 2);
  const cons = (h.risks_and_warnings || []).slice(0, 3);
  const chipsHtml = pros.length || cons.length
    ? `<div class="pf-sig-chips">
        ${pros.map((x) => `<span class="pf-sig-chip pro" title="${esc(x)}">${icon("check")}${esc(shortChip(x))}</span>`).join("")}
        ${cons.map((x) => `<span class="pf-sig-chip con" title="${esc(x)}">${icon("close")}${esc(shortChip(x))}</span>`).join("")}
      </div>`
    : "";

  const hasCandles = Boolean(an.chart_4h?.length || an.chart_1d?.length);
  const chartSection = hasCandles
    ? `<div class="pf-chart-card">
        <div class="pf-chart-top">
          <span><b>${esc(p.display)}</b> 4H · Profit &amp; Risk zones</span>
          <span class="pf-chart-hud" id="pfChartHud_${esc(p.symbol)}">Hover candles for OHLC</span>
        </div>
        <div class="chart"><svg id="pfDChart_${esc(p.symbol)}" class="pf-candle-svg"></svg></div>
      </div>`
    : renderPriceMapFallback(p, h);

  let modelBlock = "";
  if (up || op) {
    const uEv = Number(up?.ev_eur ?? 0);
    const oEv = Number(op?.ev_eur ?? 0);
    const maxEv = Math.max(8, Math.abs(uEv), Math.abs(oEv));
    const barForEv = (ev) => {
      const w = Math.min(48, Math.max(6, (Math.abs(ev) / maxEv) * 48));
      const col = ev >= 0 ? "var(--up)" : "var(--down)";
      const left = ev >= 0 ? "50%" : `${50 - w}%`;
      return `<div class="pf-div-track"><span class="pf-div-zero"></span><span class="pf-div-fill" style="left:${left};width:${w}%;background:${col}"></span></div>`;
    };
    const uWin = Math.round((up?.p_win || 0) * 100);
    const oWin = Math.round((op?.p_win || 0) * 100);
    modelBlock = `<div class="pf-diag-card">
      <div class="pf-sec-title">
        <span>Model: Long vs. Short ${helpBtn("ev")}</span>
        ${an.score != null ? `<span class="mini">Score <b>${Math.round(an.score)}/100</b></span>` : ""}
      </div>
      <div class="pf-cmp-grid">
        ${up ? `<div class="pf-cmp-row">
          <span><span class="side ${p.side}">YOUR ${p.side[0].toUpperCase()}</span></span>
          ${barForEv(uEv)}
          <b class="num ${cls(uEv)}">${fmtSignedEur(uEv, 1)}</b>
        </div>` : ""}
        ${op ? `<div class="pf-cmp-row">
          <span><span class="side ${p.side === "long" ? "short" : "long"}">OPP ${p.side === "long" ? "S" : "L"}</span></span>
          ${barForEv(oEv)}
          <b class="num ${cls(oEv)}">${fmtSignedEur(oEv, 1)}</b>
        </div>` : ""}
        <div class="pf-win-row">
          ${up ? `<div class="pf-win-box">
            <div style="display:flex;justify-content:space-between"><span>Your Win ${helpBtn("win_pct")}</span><b>${uWin}%</b></div>
            <div class="pf-win-bar"><i style="width:${uWin}%;background:${uEv >= 0 ? "var(--up)" : "var(--down)"}"></i></div>
          </div>` : ""}
          ${op ? `<div class="pf-win-box">
            <div style="display:flex;justify-content:space-between"><span>Opp Win</span><b>${oWin}%</b></div>
            <div class="pf-win-bar"><i style="width:${oWin}%;background:${oEv >= 0 ? "var(--up)" : "var(--down)"}"></i></div>
          </div>` : ""}
        </div>
        ${up ? `<div style="display:flex;gap:6px;flex-wrap:wrap">
          <span class="pf-stat-chip">E[R] <b>${up.expected_r >= 0 ? "+" : ""}${up.expected_r}R</b> ${helpBtn("er")}</span>
          <span class="pf-stat-chip">Safe Lev <b>${up.leverage}×</b> ${helpBtn("safe_lev")}</span>
        </div>` : ""}
      </div>
      ${nar.thesis || (cat.red_flags || []).length ? `<details class="pf-tiny-note">
        <summary>Read model note</summary>
        ${nar.thesis ? `<p>${esc(nar.thesis)}</p>` : ""}
        ${(cat.red_flags || []).length ? `<div class="flags" style="margin-top:6px">${cat.red_flags.map((rf) => `<span>${icon("warn")} ${esc(rf.label)}</span>`).join("")}</div>` : ""}
      </details>` : ""}
    </div>`;
  } else {
    modelBlock = `<div class="pf-diag-card">
      <div class="pf-sec-title"><span>Model: Long vs. Short</span></div>
      <div class="mini muted">Click <b>Analyze</b> above to run the 7-pillar directional model and compute stop/target levels.</div>
    </div>`;
  }

  const reps = p.replacements || [];
  let swapBlock = "";
  if (reps.length) {
    const curSc = Math.round(h.health_score ?? 50);
    const swapInner = `<div class="pf-swap-list">${reps
      .map((r) => {
        const repSym = r.display || r.symbol;
        const repSc = Math.round(Number(r.score ?? 75));
        const delta = repSc - curSc;
        return `<div class="pf-swap-vis">
          <div class="pf-swap-bars">
            <div class="pf-sb-row">
              <span>${esc(p.display)} <small class="muted">${p.side[0].toUpperCase()}</small></span>
              <div class="pf-sb-track"><i style="width:${curSc}%;background:${curSc < 55 ? "var(--down)" : "var(--warn)"}"></i></div>
              <b class="${curSc < 55 ? "down" : "warn-t"}">${curSc}</b>
            </div>
            <div class="pf-sb-row">
              <b class="up">${esc(repSym)} <small>${(r.side || "l")[0].toUpperCase()}</small></b>
              <div class="pf-sb-track"><i style="width:${Math.min(100, repSc)}%;background:var(--up)"></i></div>
              <b class="up">${repSc}</b>
            </div>
          </div>
          <div class="pf-swap-foot">
            <span class="mini"><b class="up">${delta >= 0 ? "+" : ""}${delta} pts</b> · EV <b class="${cls(r.ev_eur)}">${fmtSignedEur(r.ev_eur)}</b></span>
            <div style="display:flex;gap:4px">
              <button type="button" class="mini-btn act-primary" data-rep-qswap="${esc(r.symbol)}" data-rep-fsym="${esc(p.symbol)}" data-rep-side="${esc(r.side || "long")}">Swap</button>
              <button type="button" class="mini-btn" data-rep-mswap="${esc(r.symbol)}" data-rep-fsym="${esc(p.symbol)}" data-rep-side="${esc(r.side || "long")}">Chart</button>
              <button type="button" class="mini-btn" data-inspect-crash="${esc(r.symbol)}" title="Inspect in Perpetuals">${icon("arrowUpRight")}</button>
            </div>
          </div>
        </div>`;
      })
      .join("")}</div>`;

    swapBlock = h.needs_replacement
      ? `<div class="pf-diag-card"><div class="pf-sec-title"><span>Better Swap</span><span class="arch-pill">${esc(reps[0].match_type || "Upgrade")}</span></div>${swapInner}</div>`
      : `<details class="pf-tiny-note pf-diag-card"><summary style="margin:0;color:var(--text);font-weight:500">Better Swap Alternatives (${reps.length})</summary><div style="margin-top:8px">${swapInner}</div></details>`;
  }

  return `<div class="panel pf-detail">
    <div class="pf-detail-head">
      <div class="pf-detail-status">
        ${actionPillHtml(h)}
        <span class="pf-next">${esc(h.next_step || h.summary || "")}</span>
      </div>
      <div class="pf-detail-btns">${actButtons}</div>
    </div>

    <div>
      ${chartSection}
      <div class="pf-stat-4">
        <div><div class="k">Margin ${helpBtn("margin_locked")}</div><div class="v">${fmtEur(p.margin_used_eur)}</div></div>
        <div><div class="k">Funding/d ${helpBtn("funding")}</div><div class="v ${cls(p.est_daily_funding_eur)}">${fmtSignedEur(p.est_daily_funding_eur)}</div></div>
        <div><div class="k">Loss @ SL ${helpBtn("max_loss_sl")}</div><div class="v ${p.has_stop_loss ? "down" : "warn-t"}">${p.loss_at_stop_eur != null ? `−${fmtEur(p.loss_at_stop_eur)}` : "Uncapped"}</div></div>
        <div><div class="k">Held</div><div class="v">${p.hold_hours != null ? `${p.hold_hours}h` : "–"}</div></div>
      </div>

      ${(p.open_orders || []).length ? `<div class="pf-orders-inline">
        <div class="pf-sec-title" style="margin-bottom:4px"><span>Active Orders ${helpBtn("reduce_only")}</span></div>
        ${p.open_orders
          .map(
            (o) => `<div class="pf-ord-row">
              <span>${esc(renderOrderLabel(o))} · <b>${fmtPx(o.stop_price || o.limit_price)}</b> · ${fmtQty(o.unfilled_size)}</span>
              <button type="button" class="mini-btn act-danger" data-pf-cancel="derivatives" data-oid="${esc(o.order_id)}" data-osym="${esc(p.symbol)}">Cancel</button>
            </div>`
          )
          .join("")}
      </div>` : ""}
    </div>

    <div class="pf-diag-col">
      <div class="pf-diag-card">
        <div class="pf-sec-title">
          <span>Health Radar ${helpBtn("radar")}</span>
          ${healthBadgeHtml(h)}
        </div>
        <div class="pf-radar-wrap">${renderRadarSvg(h)}</div>
        ${chipsHtml}
      </div>
      ${modelBlock}
      ${swapBlock}
    </div>
  </div>`;
}

// ---------- SVG Candlestick Chart with Risk/Reward Zones & Hover HUD ----------
function drawPortfolioPerpChart(svgId, pos) {
  const svg = document.getElementById(svgId);
  if (!svg) return;
  const an = pos.analysis || {};
  const full = an.chart_4h || an.chart_1d || [];
  const W = Math.max(320, Math.round(svg.clientWidth || 540));
  const H = Math.round(svg.clientHeight || 240);
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  if (!full.length) return;
  const data = full.slice(-90);
  const h = pos.health || {};
  const padL = 6;
  const padR = 82;
  const padT = 10;
  const padB = 18;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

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
  const y = (v) => padT + (1 - (v - lo) / (hi - lo)) * plotH;
  const cw = plotW / data.length;
  const css = getComputedStyle(document.documentElement);
  const gv = (k) => css.getPropertyValue(k).trim();
  const up = gv("--up");
  const down = gv("--down");
  const faint = gv("--faint");
  const grid = gv("--line-soft");
  const ink = gv("--bg");

  let g = "";
  const isShort = pos.side === "short";
  if (pos.entry_price > 0) {
    const yEnt = y(pos.entry_price);
    if (tp > 0 && (isShort ? tp < pos.entry_price : tp > pos.entry_price)) {
      const yTp = y(tp);
      g += `<rect x="${padL}" y="${Math.min(yEnt, yTp)}" width="${plotW}" height="${Math.abs(yTp - yEnt)}" fill="rgba(74, 222, 128, 0.07)"/>`;
    }
    if (sl > 0 && (isShort ? sl > pos.entry_price : sl < pos.entry_price)) {
      const ySl = y(sl);
      g += `<rect x="${padL}" y="${Math.min(yEnt, ySl)}" width="${plotW}" height="${Math.abs(ySl - yEnt)}" fill="rgba(248, 113, 113, 0.07)"/>`;
    }
  }

  const step = niceStep((hi - lo) / 5);
  for (let t = Math.ceil(lo / step) * step; t <= hi; t += step) {
    g += `<line x1="${padL}" x2="${padL + plotW}" y1="${y(t)}" y2="${y(t)}" stroke="${grid}" stroke-width="1"/><text x="${padL + plotW + 6}" y="${y(t) + 4}" fill="${faint}" font-family="var(--f-mono)" font-size="10">${fmtPx(t)}</text>`;
  }

  const maxV = Math.max(1, ...data.map((d) => Number(d[5] || 0)));
  const smaPts = [];
  data.forEach((d, i) => {
    const [, o, hh, l, c, vol] = d;
    const x = padL + i * cw + cw / 2;
    const vh = (Number(vol || 0) / maxV) * (plotH * 0.16);
    if (vh > 0.5) {
      g += `<rect x="${x - cw * 0.3}" y="${padT + plotH - vh}" width="${Math.max(1, cw * 0.6)}" height="${vh}" fill="${c >= o ? "rgba(74,222,128,0.16)" : "rgba(248,113,113,0.16)"}"/>`;
    }
    const col = c >= o ? up : down;
    g += `<line x1="${x}" x2="${x}" y1="${y(hh)}" y2="${y(l)}" stroke="${col}" stroke-width="1"/><rect x="${x - cw * 0.34}" y="${y(Math.max(o, c))}" width="${Math.max(1, cw * 0.68)}" height="${Math.max(1, Math.abs(y(o) - y(c)))}" fill="${col}"/>`;
    const win = data.slice(Math.max(0, i - 19), i + 1);
    const avg = win.reduce((s, item) => s + Number(item[4]), 0) / win.length;
    smaPts.push(`${x.toFixed(1)},${y(avg).toFixed(1)}`);
  });
  if (smaPts.length > 1) {
    g += `<polyline points="${smaPts.join(" ")}" fill="none" stroke="#6ea8fe" stroke-width="1.2" opacity="0.8"/>`;
  }

  const lvls = [
    [tp, up, "TP", "4 3", ink],
    [pos.entry_price, "#6ea8fe", "Ent", "2 3", ink],
    [sl, down, pos.has_stop_loss ? "SL" : "RecSL", "4 3", ink],
    [pos.est_liquidation, "#f59e0b", "Liq", "2 2", ink],
  ].filter((x) => x[0] > 0);
  const tags = lvls.map((l) => ({ l, ty: y(l[0]) })).sort((a, b) => a.ty - b.ty);
  for (let i = 1; i < tags.length; i++) if (tags[i].ty - tags[i - 1].ty < 16) tags[i].ty = tags[i - 1].ty + 16;
  for (const { l: [val, col, lbl, dash, txt], ty } of tags) {
    const cty = Math.max(10, Math.min(H - 10, ty));
    g += `<line x1="${padL}" x2="${padL + plotW}" y1="${y(val)}" y2="${y(val)}" stroke="${col}" stroke-width="1.2" stroke-dasharray="${dash}"/><rect x="${padL + plotW + 2}" y="${cty - 8}" width="${padR - 4}" height="15" rx="0" fill="${col}"/><text x="${padL + plotW + 5}" y="${cty + 3}" fill="${txt}" font-family="var(--f-mono)" font-size="9.5" font-weight="600">${lbl} ${fmtPx(val).replace("$", "")}</text>`;
  }

  // Hover hit rects for interactive OHLC HUD
  data.forEach((d, i) => {
    g += `<rect class="pf-candle-hit" data-cidx="${i}" x="${padL + i * cw}" y="${padT}" width="${cw}" height="${plotH}" fill="transparent"/>`;
  });

  svg.innerHTML = g;
  const hud = document.getElementById(`pfChartHud_${pos.symbol}`);
  if (hud) {
    svg.addEventListener("mousemove", (e) => {
      const hit = e.target.closest?.(".pf-candle-hit");
      if (!hit) return;
      const bar = data[Number(hit.dataset.cidx)];
      if (!bar) return;
      const dt = new Date(bar[0] * 1000).toLocaleDateString([], { month: "short", day: "numeric" });
      hud.innerHTML = `${dt} · O <b>${fmtPx(bar[1])}</b> H <b>${fmtPx(bar[2])}</b> L <b>${fmtPx(bar[3])}</b> C <b class="${bar[4] >= bar[1] ? "up" : "down"}">${fmtPx(bar[4])}</b>`;
    });
  }
}

// ---------- Trade Modal & Quick Actions ----------
function findDerivPos(sym) {
  const u = String(sym || "").toUpperCase();
  return (pstate.data?.derivatives?.positions || []).find((p) => String(p.symbol || "").toUpperCase() === u);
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

async function executeSwapAction(fromSym, toSym, toSide = "long", openModal = false) {
  const fromPos = findDerivPos(fromSym);
  if (!fromPos) return;
  if (openModal) {
    pstate.callbacks.onOpenTradeModal?.({
      venue: "derivatives",
      symbol: toSym,
      mode: "swap",
      side: toSide,
      defaults: { swap_from: fromPos },
      onExecuted: () => refreshOrderLog(),
    });
    return;
  }
  try {
    const ctx = await api(`/api/trade/context/derivatives/${encodeURIComponent(toSym)}?tf=4h&bars=60`);
    const sp = ctx.spec || {};
    const an = ctx.analysis || {};
    const livePx = Number(ctx.ticker?.mark || ctx.ticker?.price || 0);
    const eurusd = pstate.data?.combined?.eurusd || 1.08;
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
  } catch (err) {
    pstate.keyErr = err.message;
    renderPortfolio();
  }
}

async function cancelKrakenOrder(orderId, symbol) {
  await pstate.callbacks.onQuickExecute?.(
    "/api/trade/cancel",
    { venue: "derivatives", order_id: orderId, symbol },
    { label: "Cancel order", onSuccess: () => refreshOrderLog() }
  );
}

function bindHeroEvents(root) {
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
    el.addEventListener("click", () => openDerivModal(el.dataset.pfOpenSym, "protect"))
  );
  $$("[data-pf-qswap]", root).forEach((el) =>
    el.addEventListener("click", () => {
      const sw = (pstate._auditSwaps || [])[Number(el.dataset.pfQswap)];
      if (!sw) return;
      executeSwapAction(sw.current_symbol, sw.replacement.symbol, sw.replacement.side || "long", false);
    })
  );
  $$("[data-pf-mswap]", root).forEach((el) =>
    el.addEventListener("click", () => {
      const sw = (pstate._auditSwaps || [])[Number(el.dataset.pfMswap)];
      if (!sw) return;
      executeSwapAction(sw.current_symbol, sw.replacement.symbol, sw.replacement.side || "long", true);
    })
  );
  $$("[data-pfjump-sym]", root).forEach((el) =>
    el.addEventListener("click", () => jumpToPortfolioPosition(el.dataset.pfjumpSym))
  );
  $$("[data-inspect-crash]", root).forEach((el) =>
    el.addEventListener("click", () => pstate.callbacks.onInspectInCrash?.(el.dataset.inspectCrash))
  );
  $$("[data-run-crash]", root).forEach((el) =>
    el.addEventListener("click", () => pstate.callbacks.onRunCrashScan?.())
  );
}

// ---------- Public Exports ----------
export async function initPortfolio(callbacks = {}) {
  if (pstate.inited) return;
  pstate.inited = true;
  pstate.callbacks = { ...pstate.callbacks, ...callbacks };
  initHelpSystem();
  connectPortfolioSSE();
  await loadPortfolioStatus();
  await loadPortfolio();
  if (pstate.status?.credentials?.futures_configured) {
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
  renderPortfolio();
}

export async function onCrashScanCompleted() {
  if (!pstate.inited) return;
  if (pstate.status?.credentials?.futures_configured) {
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

export function jumpToPortfolioPosition(symbol) {
  const symU = String(symbol || "").toUpperCase();
  pstate.derivFilter = { kind: "all", q: "" };
  pstate.derivOpen.add(symU);
  renderPortfolio();
  requestAnimationFrame(() =>
    document.querySelector(`#pfDerivRows tr.row[data-dsym="${symU}"]`)?.scrollIntoView({ behavior: "smooth", block: "start" })
  );
}
