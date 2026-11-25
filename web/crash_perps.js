// Remora Crash Dips · Perpetual Contracts Suite (vanilla ES module, zero build step).
import { icon } from "/static/icons.js";
import { helpBtn, registerHelpTerms } from "/static/help.js";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

registerHelpTerms({
  perp_overview: {
    title: "Perpetuals Market Scanner",
    body: "Scans all ~196 Kraken perpetuals and selects the highest-conviction Long and Short trades sized to your risk budget.",
    tip: "Every trade comes with suggested Entry, Stop-Loss, Target, and safe Leverage.",
  },
  perp_risk: {
    title: "Risk Profile (Kelly Sizing)",
    body: "Controls how aggressive trade sizing is: Conservative risks ~1% per stop, Balanced ~2%, and Growth ~3%.",
  },
  perp_mood: {
    title: "Market Mood & Breadth",
    body: "Compact pulse combining Crash Severity (0–100 stress index), Crypto Fear & Greed (0–100 sentiment), VIX volatility, and 24h market breadth (% green).",
    tip: "Used automatically in the background to size safer stops — you can focus on the trade picks below.",
  },
  perp_funding: {
    title: "Funding Skew & Scan Mix",
    body: "Shows whether Shorts are paying Longs (negative 8h funding) and how many contracts qualified Long vs. Short across the scan.",
  },
  perp_cohorts: {
    title: "Asset Cohort Dispersion",
    body: "Groups Kraken perpetuals by theme and shows their 7-day median move. Click any bar to filter the table below.",
  },
  perp_pillars: {
    title: "7-Pillar Scoring Model",
    body: "Scores each contract 0–100 across Dislocation, Positioning, Technicals, Quality, Backtest, Catalysts, and Liquidity. Arrows (↑L / ↓S) show which side each pillar favors.",
  },
  perp_odds: {
    title: "Outcome Odds & R:R",
    body: "Splits probability into Target hit (green), Timeout (gray), and Stop hit (red), paired with Reward-to-Risk ratio.",
    tip: "Even a 38% win rate at 2.5:1 R:R is strongly profitable over time.",
  },
  perp_ev: {
    title: "Expected Value (EV) & E[R]",
    body: "Average euro profit or loss expected per trade after fees, spread, and funding costs.",
    tip: "Remora only recommends trades with positive EV (+€).",
  },
  perp_book: {
    title: "Recommended Trades (L/S Book)",
    body: "Top uncorrelated Long & Short setups that fit within your EUR budget while capping combined stop-losses at 30%.",
  },
  perp_score: {
    title: "Conviction Score (0–100)",
    body: "Weighted blend of all 7 pillars. 75+ is Strong Trade; 60–74 is Tactical; below 55 is Watch / No Edge.",
  },
  perp_oi: {
    title: "Open Interest & Crowding",
    body: "Total dollar value of active contracts across Kraken, Binance, Bybit, and Hyperliquid.",
  },
});

const PERP_TIER_META = {
  strong_trade: { label: "Strong", fullLabel: "Strong Trade", cls: "st" },
  tactical_trade: { label: "Tactical", fullLabel: "Tactical Trade", cls: "tt" },
  watch: { label: "Watch", fullLabel: "Watch", cls: "wt" },
  no_edge: { label: "No Edge", fullLabel: "No Edge", cls: "ne" },
};

const QUICK_PERPS = ["BTC", "ETH", "SOL", "NVDAx", "QQQx", "MSTRx", "HYPE", "XAU", "WTIOIL", "SOXL"];

let _perpPortfolioLookup = {};
export function setPerpPortfolioLookup(map) {
  _perpPortfolioLookup = map || {};
}
function derivHeldFor(ctx, sym) {
  const key = String(sym || "").toUpperCase();
  return ctx?.cstate?.portfolio?.lookup?.deriv_by_symbol?.[key] || _perpPortfolioLookup[key] || null;
}

function fmtPx(x) {
  if (x == null || isNaN(x)) return "–";
  const a = Math.abs(x);
  const d = a >= 1000 ? 1 : a >= 100 ? 2 : a >= 1 ? 3 : a >= 0.01 ? 5 : 8;
  return "$" + Number(x).toLocaleString("en-US", { minimumFractionDigits: Math.min(d, 2), maximumFractionDigits: d });
}
const fmtNum = (x, d = 1) => (x == null || isNaN(x) ? "–" : Number(x).toFixed(d));
const fmtPct = (x, d = 1, sign = false) =>
  x == null || isNaN(x) ? "–" : `${sign && x > 0 ? "+" : ""}${Number(x).toFixed(d)}%`;
const fmtEur = (x, d = 2) =>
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
function niceStep(raw) {
  const p = Math.pow(10, Math.floor(Math.log10(Math.max(raw, 1e-9))));
  const f = raw / p;
  return (f < 1.5 ? 1 : f < 3 ? 2 : f < 7 ? 5 : 10) * p;
}

function sideBadgeHtml(side, labelOverride) {
  if (side === "long") return `<span class="side long">${esc(labelOverride || "LONG")}</span>`;
  if (side === "short") return `<span class="side short">${esc(labelOverride || "SHORT")}</span>`;
  return `<span class="side none">${esc(labelOverride || "NO EDGE")}</span>`;
}

// ---------- Visual SVG Helpers ----------
function renderConvictionRing(score, tier, size = 30) {
  const s = Math.max(0, Math.min(100, Number(score) || 0));
  const col =
    tier === "strong_trade"
      ? "var(--up)"
      : tier === "tactical_trade"
        ? "#7dd3fc"
        : tier === "watch"
          ? "var(--warn)"
          : "var(--faint)";
  const sw = size >= 40 ? 3.5 : 2.6;
  const r = size / 2 - sw - (size >= 40 ? 4 : 1.5);
  const cx = size / 2;
  const cy = size / 2;
  const C = 2 * Math.PI * r;
  const fs = size >= 40 ? 14 : 9.5;
  let ticks = "";
  if (size >= 40) {
    for (let a = 0; a < 360; a += 30) {
      const rad = (a * Math.PI) / 180;
      const x1 = cx + Math.cos(rad) * (r + 3);
      const y1 = cy + Math.sin(rad) * (r + 3);
      const x2 = cx + Math.cos(rad) * (r + 5);
      const y2 = cy + Math.sin(rad) * (r + 5);
      ticks += `<line x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" stroke="var(--line-strong)" stroke-width="1"/>`;
    }
  }
  return `<svg width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" style="flex-shrink:0" aria-label="Score ${Math.round(s)} of 100">
    ${ticks}
    <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="oklch(0.26 0.004 270)" stroke-width="${sw}"/>
    <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${col}" stroke-width="${sw}" stroke-linecap="butt" stroke-dasharray="${((s / 100) * C).toFixed(2)} ${C.toFixed(2)}" transform="rotate(-90 ${cx} ${cy})"/>
    <text x="${cx}" y="${(cy + fs * 0.35).toFixed(1)}" text-anchor="middle" fill="oklch(0.94 0.002 270)" font-family="var(--f-mono)" font-size="${fs}" font-weight="600">${Math.round(s)}</text>
  </svg>`;
}

function renderPerpSparkline(r) {
  const bars = (r.chart_4h?.length >= 2 ? r.chart_4h : r.chart_1d || []).slice(-24);
  if (bars.length < 2) return `<span class="muted">–</span>`;
  const closes = bars.map((d) => Number(d[4])).filter((v) => !isNaN(v));
  if (closes.length < 2) return `<span class="muted">–</span>`;
  const lo = Math.min(...closes);
  const hi = Math.max(...closes);
  const span = hi - lo || Math.abs(hi) * 0.01 || 1;
  const W = 72;
  const H = 24;
  const pts = closes
    .map((v, i) => {
      const x = (i / (closes.length - 1)) * (W - 4) + 2;
      const y = H - 3 - ((v - lo) / span) * (H - 6);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
  const col = closes[closes.length - 1] >= closes[0] ? "var(--up)" : "var(--down)";
  return `<svg class="pp-spark" viewBox="0 0 ${W} ${H}" aria-hidden="true"><polyline points="${pts}" fill="none" stroke="${col}" stroke-width="1.25" stroke-linecap="butt" stroke-linejoin="miter"/></svg>`;
}

function renderCohortSvg(groups, activeGroup) {
  const list = groups || [];
  if (!list.length) return `<p class="muted mini">Cohort dispersion loads after perpetual pulse completes.</p>`;
  const W = 520;
  const rowH = 22;
  const topP = 6;
  const botP = 4;
  const H = topP + list.length * rowH + botP;
  const cx = 278;
  const maxAbs = Math.max(5, ...list.map((g) => Math.abs(g.med_7d_pct ?? 0)));
  const halfW = 140;

  let svg = `<line x1="${cx}" y1="${topP}" x2="${cx}" y2="${H - botP}" stroke="var(--line-strong)" stroke-width="1"/>`;
  list.forEach((g, i) => {
    const y = topP + i * rowH;
    const r7 = g.med_7d_pct ?? 0;
    const w = Math.max(4, (Math.abs(r7) / maxAbs) * halfW);
    const bx = r7 >= 0 ? cx + 1 : cx - w - 1;
    const col = r7 >= 0 ? "oklch(0.71 0.165 153)" : "oklch(0.665 0.195 23)";
    const tx = r7 >= 0 ? bx + w + 5 : bx - 5;
    const anchor = r7 >= 0 ? "start" : "end";
    const active = activeGroup === g.group;
    const tradeTxt = g.recommended_count ? `${g.recommended_count} trade${g.recommended_count > 1 ? "s" : ""}` : `${g.count}p`;
    const tradeCol = g.recommended_count ? "oklch(0.71 0.165 153)" : "oklch(0.56 0.006 270)";
    svg += `<g class="pp-coh-row ${active ? "active" : ""}" data-pgroup="${esc(g.group)}">
      <title>${esc(g.group)}: ${g.count} perps (${g.recommended_count} recommended) · 24h ${fmtPct(g.med_24h_pct, 1, true)} · DD ${fmtPct(g.med_dd_pct, 1)} · Med fund ${fmtPct(g.med_funding_8h_pct, 4, true)}/8h. Click to filter.</title>
      <rect class="coh-hit" x="0" y="${y}" width="${W}" height="${rowH}" fill="transparent" rx="0"/>
      <text x="8" y="${y + 14.5}" fill="oklch(0.92 0.003 270)" font-size="10.5" font-weight="${active ? "600" : "500"}">${esc(g.group)}</text>
      <rect x="${bx.toFixed(1)}" y="${y + 5}" width="${w.toFixed(1)}" height="11" rx="0" fill="${col}" fill-opacity="0.82"/>
      <text x="${tx.toFixed(1)}" y="${y + 14.5}" text-anchor="${anchor}" fill="${col}" font-family="var(--f-mono)" font-size="9.5" font-weight="600">${fmtPct(r7, 1, true)}</text>
      <text x="510" y="${y + 14.5}" text-anchor="end" fill="${tradeCol}" font-family="var(--f-mono)" font-size="9" font-weight="${g.recommended_count ? "600" : "400"}">${esc(tradeTxt)}</text>
    </g>`;
  });
  return `<svg class="pp-cohort-svg" viewBox="0 0 ${W} ${H}">${svg}</svg>`;
}

function renderMiniTradeMap(p) {
  const W = 320;
  const H = 56;
  const padL = 42;
  const padR = 42;
  const y = 28;
  const rawPts = [
    { lbl: "Liq", val: p.liquidation, col: "oklch(0.8 0.13 78)" },
    { lbl: "Stp", val: p.stop, col: "oklch(0.665 0.195 23)" },
    { lbl: "Ent", val: p.entry, col: "#6ea8fe" },
    { lbl: "Tgt", val: p.target, col: "oklch(0.71 0.165 153)" },
  ].filter((pt) => pt.val != null && !isNaN(pt.val) && pt.val > 0);
  if (rawPts.length < 2) return "";

  const lo = Math.min(...rawPts.map((pt) => pt.val));
  const hi = Math.max(...rawPts.map((pt) => pt.val));
  const span = hi - lo || hi * 0.01 || 1;
  const xOf = (v) => padL + ((v - lo) / span) * (W - padL - padR);

  const sorted = [...rawPts].sort((a, b) => a.val - b.val).map((pt, i) => ({
    ...pt,
    x: xOf(pt.val),
    pos: i % 2 === 0 ? "top" : "bot",
    tx: xOf(pt.val),
  }));

  // Prevent same-side price labels from colliding when Liq sits far out.
  for (const sidePos of ["top", "bot"]) {
    const lane = sorted.filter((pt) => pt.pos === sidePos);
    for (let i = 1; i < lane.length; i++) {
      if (lane[i].tx - lane[i - 1].tx < 76) {
        lane[i].tx = Math.min(W - padR + 8, lane[i - 1].tx + 76);
      }
    }
  }

  let svg = `<rect x="${padL}" y="${y - 2.5}" width="${W - padL - padR}" height="5" rx="0" fill="oklch(0.2 0.003 270)"/>`;
  if (p.entry > 0 && p.stop > 0) {
    const xE = xOf(p.entry);
    const xS = xOf(p.stop);
    svg += `<rect x="${Math.min(xE, xS).toFixed(1)}" y="${y - 2.5}" width="${Math.max(3, Math.abs(xE - xS)).toFixed(1)}" height="5" rx="0" fill="rgba(248, 113, 113, 0.36)"/>`;
  }
  if (p.entry > 0 && p.target > 0) {
    const xE = xOf(p.entry);
    const xT = xOf(p.target);
    svg += `<rect x="${Math.min(xE, xT).toFixed(1)}" y="${y - 2.5}" width="${Math.max(3, Math.abs(xT - xE)).toFixed(1)}" height="5" rx="0" fill="rgba(74, 222, 128, 0.36)"/>`;
  }

  sorted.forEach((pt) => {
    const ty = pt.pos === "top" ? y - 10 : y + 17;
    if (Math.abs(pt.tx - pt.x) > 4) {
      svg += `<line x1="${pt.x.toFixed(1)}" y1="${y}" x2="${pt.tx.toFixed(1)}" y2="${pt.pos === "top" ? y - 6 : y + 6}" stroke="${pt.col}" stroke-width="0.8" opacity="0.6"/>`;
    }
    svg += `<circle cx="${pt.x.toFixed(1)}" cy="${y}" r="3" fill="${pt.col}" stroke="oklch(0.155 0.003 270)" stroke-width="1.2"/>`;
    svg += `<text x="${pt.tx.toFixed(1)}" y="${ty}" text-anchor="middle" fill="${pt.col}" font-family="var(--f-mono)" font-size="8.5" font-weight="600">${pt.lbl} ${fmtPx(pt.val)}</text>`;
  });
  return `<svg class="pp-map-svg" viewBox="0 0 ${W} ${H}">${svg}</svg>`;
}

function renderBookPayoffSvg(pf, cap) {
  const gain = Number(pf.total_est_gain_eur) || 0;
  const ev = Number(pf.total_ev_eur) || 0;
  const loss = Math.abs(Number(pf.total_est_loss_eur) || 0);
  const stopCap = cap * 0.3;

  const W = 310;
  const H = 66;
  const zeroX = 148;
  const maxPos = Math.max(10, gain, ev, 1);
  const maxNeg = Math.max(10, loss, stopCap, 1);
  const posScale = 104 / maxPos;
  const negScale = 52 / maxNeg;
  const capX = zeroX - stopCap * negScale;

  const gainW = gain > 0 ? Math.max(4, gain * posScale) : 0;
  const evW = Math.abs(ev) > 0.01 ? Math.max(3, Math.abs(ev) * (ev >= 0 ? posScale : negScale)) : 2;
  const lossW = loss > 0 ? Math.max(4, loss * negScale) : 0;
  const evX = ev >= 0 ? zeroX + 1 : zeroX - evW - 1;
  const evCol = ev >= 0 ? "#7dd3fc" : "oklch(0.665 0.195 23)";
  const evTxtX = ev >= 0 ? evX + evW + 5 : evX - 5;
  const evAnchor = ev >= 0 ? "start" : "end";

  return `<svg class="pp-payoff-svg" viewBox="0 0 ${W} ${H}">
    <line x1="${zeroX}" y1="4" x2="${zeroX}" y2="56" stroke="var(--line-strong)" stroke-width="1"/>
    <line x1="${capX.toFixed(1)}" y1="4" x2="${capX.toFixed(1)}" y2="54" stroke="oklch(0.8 0.13 78)" stroke-dasharray="3 2" stroke-width="1"/>
    <text x="${capX.toFixed(1)}" y="63" text-anchor="middle" fill="oklch(0.8 0.13 78)" font-family="var(--f-mono)" font-size="8.5">30% cap</text>

    <text x="2" y="15" fill="oklch(0.72 0.005 270)" font-size="10">Max Gain</text>
    <rect x="${zeroX + 1}" y="6" width="${gainW.toFixed(1)}" height="10" rx="0" fill="oklch(0.71 0.165 153)"/>
    <text x="${(zeroX + 1 + gainW + 5).toFixed(1)}" y="14.5" fill="oklch(0.71 0.165 153)" font-family="var(--f-mono)" font-size="9.5" font-weight="600">${fmtSignedEur(gain, 1)}</text>

    <text x="2" y="33" fill="oklch(0.72 0.005 270)" font-size="10">Expected EV</text>
    <rect x="${evX.toFixed(1)}" y="24" width="${evW.toFixed(1)}" height="10" rx="0" fill="${evCol}"/>
    <text x="${evTxtX.toFixed(1)}" y="32.5" text-anchor="${evAnchor}" fill="${evCol}" font-family="var(--f-mono)" font-size="9.5" font-weight="600">${fmtSignedEur(ev, 1)}</text>

    <text x="2" y="51" fill="oklch(0.72 0.005 270)" font-size="10">All Stops</text>
    <rect x="${(zeroX - lossW - 1).toFixed(1)}" y="42" width="${lossW.toFixed(1)}" height="10" rx="0" fill="oklch(0.665 0.195 23)"/>
    <text x="${(zeroX - lossW - 6).toFixed(1)}" y="50.5" text-anchor="end" fill="oklch(0.665 0.195 23)" font-family="var(--f-mono)" font-size="9.5" font-weight="600">−${loss.toFixed(1)} €</text>
  </svg>`;
}

// ---------- 1. Compact Toolbar + Slim Market Pulse Strip ----------
export function renderPerpMacroSection(ctx) {
  const { cstate } = ctx;
  const el = $("#crashMacro");
  if (!el) return;
  const ps = cstate.perps;
  const m = ps.macro;
  const sm = ps.scan?.summary;
  const counts = sm?.counts || {};
  const cov = sm?.coverage || {};
  const region = (cstate.status?.settings?.region || "eu").toUpperCase();

  const futEq = cstate.portfolio?.derivatives?.connected ? cstate.portfolio.derivatives.account?.margin_equity_eur : null;
  const rightCtrlHtml = `<div class="pp-tb-right">
    <div class="chips" id="perpRiskChips" title="Kelly risk profile for perpetual position sizing">
      ${["conservative", "balanced", "growth"]
        .map((rp) => `<button type="button" data-rp="${rp}" class="${ps.riskProfile === rp ? "on" : ""}">${rp[0].toUpperCase() + rp.slice(1)}</button>`)
        .join("")}
    </div>
    ${helpBtn("perp_risk")}
    <label class="cap-in" title="Total perpetual capital in EUR for margin & leverage sizing">
      <span>Budget €</span>
      <input type="number" id="perpCapInput" value="${esc(ps.capitalEur)}" min="25" step="50" />
    </label>
    ${futEq && futEq >= 10 ? `<button type="button" class="mini-btn" id="perpUseKrakenCap" data-kcap="${futEq}" title="Fill Perp budget from live Kraken Futures equity">Kraken ${fmtEur(futEq, 0)}</button>` : ""}
    <button type="button" class="ghost" id="perpRefreshMacro" title="Refresh live macro, VIX, Crypto F&amp;G &amp; funding">${icon("refresh")}Macro</button>
    <button type="button" class="scan ${cstate.running ? "running" : ""}" id="perpScanBtn"><span class="scan-label">${cstate.running ? "Scanning perps… (cancel)" : "Scan all perpetuals"}</span></button>
  </div>`;

  if (!m) {
    el.innerHTML = `<div class="pp-toolbar">
      <div class="pp-tb-left">
        <h1>Perpetuals</h1>
        <span class="arch-pill">${esc(region)}</span>
        ${helpBtn("perp_overview")}
        <span class="mini muted">Loading live telemetry…</span>
      </div>
      ${rightCtrlHtml}
    </div>`;
    bindPerpMacroControls(ctx);
    return;
  }

  const d = m.diagnosis || {};
  const reg = m.perp_regime || {};
  const pulse = m.perp_pulse || {};
  const bm = m.benchmarks || {};
  const vix = m.vix || {};
  const tr = m.treasury || {};
  const fng = m.fng || {};
  const btcPulse = (pulse.contracts || {}).PF_XBTUSD || {};
  const spy = bm.SPY || {};
  const qqq = bm.QQQ || {};
  const smh = bm.SMH || {};
  const sev = Math.max(0, Math.min(100, Number(d.severity_score ?? 50)));
  const sevCol = sev >= 70 ? "var(--down)" : sev >= 45 ? "var(--warn)" : "var(--up)";
  const sevCls = sev >= 70 ? "down" : sev >= 45 ? "warn-t" : "up";
  const fngVal = fng.value;
  const fngCol = fngVal == null ? "var(--mute)" : fngVal <= 25 ? "var(--down)" : fngVal >= 70 ? "var(--up)" : "var(--warn)";
  const fngCls = fngVal == null ? "" : fngVal <= 25 ? "down" : fngVal >= 70 ? "up" : "warn-t";
  const vixCls = vix.close >= 30 ? "down" : vix.close >= 22 ? "warn-t" : "up";

  const pctGreen = pulse.pct_green_24h != null ? Math.max(0, Math.min(100, Number(pulse.pct_green_24h))) : null;
  const pctNegFund = pulse.pct_negative_funding != null ? Math.max(0, Math.min(100, Number(pulse.pct_negative_funding))) : null;

  const scanMixHtml = sm
    ? `<span><b class="up">${counts.longs || 0}L</b> / <b class="down">${counts.shorts || 0}S</b> <span class="muted">(${counts.strong_trade || 0} Strong · ${counts.tactical_trade || 0} Tact of ${cov.scanned || 0} · ${sm.duration_s}s)</span></span>`
    : `<span class="muted">~196 Kraken perps ready</span>`;

  const driversHtml = (d.drivers || [])
    .map(
      (dr) => `<div class="pp-drv-item ${dr.severity === "critical" ? "crit" : ""}">
        <b>${esc(dr.title)}</b> <span class="muted">(${esc(dr.severity)})</span> · ${esc(dr.impact)}
      </div>`
    )
    .join("");

  const eventsHtml = (m.macro_events || [])
    .slice(0, 5)
    .map(
      (e) =>
        `<span class="pp-stat-chip"><b>${esc(e.title)}</b> <span class="muted">${esc(e.country)} · ${e.hours_from_now < 0 ? "released" : `in ${Math.round(e.hours_from_now)}h`}</span></span>`
    )
    .join("");

  el.innerHTML = `
    <div class="pp-toolbar">
      <div class="pp-tb-left">
        <h1>Perpetuals</h1>
        <span class="tier-pill tt">${esc(reg.label || d.phase || "Live Regime")}</span>
        <span class="arch-pill">${esc(region)}</span>
        ${helpBtn("perp_overview")}
      </div>
      ${rightCtrlHtml}
    </div>

    <div class="pp-pulse-strip">
      <div class="pp-pulse-groups">
        <div class="pp-pulse-grp">
          <span>Market Mood ${helpBtn("perp_mood")}</span>
          <span class="pp-mini-meter" title="Crash Severity Index: ${sev}/100 (${esc(d.phase || "regime")})">
            <span class="pp-dot" style="background:${sevCol}"></span>
            <span>Severity <b class="${sevCls}">${sev}</b></span>
            <span class="pp-mini-bar"><i style="width:${sev}%;background:${sevCol}"></i></span>
          </span>
          <span class="pp-mini-meter" title="Crypto Fear & Greed: ${fngVal ?? "–"} (${esc(fng.label || "–")})">
            <span class="pp-dot" style="background:${fngCol}"></span>
            <span>F&amp;G <b class="${fngCls}">${fngVal ?? "–"}</b></span>
          </span>
          <span title="Cboe VIX close ${fmtNum(vix.close, 2)} (High ${fmtNum(vix.high, 2)})">VIX <b class="${vixCls}">${fmtNum(vix.close, 1)}</b></span>
          ${
            pctGreen != null
              ? `<span class="pp-mini-meter" title="24h Market Breadth: ${pctGreen}% green across Kraken perpetuals">
                  <span class="pp-mini-bar"><i style="width:${pctGreen}%;background:var(--up)"></i><i style="width:${100 - pctGreen}%;background:var(--down)"></i></span>
                  <span>${pctGreen}% green</span>
                </span>`
              : ""
          }
        </div>

        <span class="pp-vdiv"></span>

        <div class="pp-pulse-grp">
          <span>Scan &amp; Funding ${helpBtn("perp_funding")}</span>
          ${
            pctNegFund != null
              ? `<span class="pp-mini-meter" title="${pctNegFund}% contracts have negative funding (Shorts pay Longs) · Med ${fmtPct(pulse.median_funding_8h_pct, 4, true)}/8h · Vol ${fmtBigUsd(pulse.total_volume_24h_usd)}">
                  <span class="pp-mini-bar"><i style="width:${pctNegFund}%;background:var(--up)"></i><i style="width:${100 - pctNegFund}%;background:var(--down)"></i></span>
                  <span>${pctNegFund}% neg</span>
                </span>`
              : ""
          }
          ${scanMixHtml}
        </div>
      </div>

      <button type="button" class="mini-btn" id="toggleMarketDetailsBtn">
        Cohorts &amp; Drivers ${ps.showMarketDetails ? "↑" : "↓"}
      </button>
    </div>

    ${
      ps.showMarketDetails
        ? `<div class="pp-pulse-drawer">
            <div>
              <div class="pp-card-head" style="margin-bottom:5px">
                <span class="lbl">Cohort 7d Performance ${helpBtn("perp_cohorts")}</span>
                <span class="mini muted">Click any bar to filter board</span>
              </div>
              ${renderCohortSvg(m.perp_groups || [], ps.filters.group)}
            </div>
            <div>
              <div class="pp-card-head" style="margin-bottom:5px">
                <span class="lbl">Macro Drivers, Calendar &amp; Benchmarks</span>
                <span class="mini muted">Liq buffer ≥${reg.liq_buffer || 1.6}× stop</span>
              </div>
              ${driversHtml ? `<div class="pp-drv-list">${driversHtml}</div>` : `<p class="muted mini">No elevated crash drivers flagged.</p>`}
              <div class="pp-bench-row">
                <span class="pp-stat-chip">BTC <b class="${cls(btcPulse.chg_24h_pct)}">${fmtPct(btcPulse.chg_24h_pct, 1, true)}</b></span>
                <span class="pp-stat-chip">SPY <b class="${cls(spy.ret_1w)}">${fmtPct(spy.ret_1w, 1, true)}</b></span>
                <span class="pp-stat-chip">QQQ <b class="${cls(qqq.ret_1w)}">${fmtPct(qqq.ret_1w, 1, true)}</b></span>
                <span class="pp-stat-chip">SMH <b class="${cls(smh.ret_1w)}">${fmtPct(smh.ret_1w, 1, true)}</b></span>
                <span class="pp-stat-chip">10Y <b>${tr.y10 != null ? tr.y10.toFixed(2) + "%" : "–"}</b></span>
              </div>
              ${eventsHtml ? `<div class="pp-bench-row">${eventsHtml}</div>` : ""}
            </div>
          </div>`
        : ""
    }
  `;
  bindPerpMacroControls(ctx);
}

function bindPerpMacroControls(ctx) {
  const { cstate, onStartPerpScan, onCancelScan, onRefreshMacro } = ctx;
  const ps = cstate.perps;

  $$("#perpRiskChips button").forEach((b) =>
    b.addEventListener("click", () => {
      ps.riskProfile = b.dataset.rp;
      $$("#perpRiskChips button").forEach((x) => x.classList.toggle("on", x === b));
    })
  );
  const capIn = $("#perpCapInput");
  if (capIn) {
    capIn.addEventListener("change", () => {
      const v = parseFloat(capIn.value);
      if (v >= 25) ps.capitalEur = v;
    });
  }
  $("#perpUseKrakenCap")?.addEventListener("click", (e) => {
    const v = Math.round(parseFloat(e.currentTarget.dataset.kcap));
    if (v >= 10) {
      ps.capitalEur = v;
      if (capIn) capIn.value = String(v);
    }
  });
  const ref = $("#perpRefreshMacro");
  if (ref) {
    ref.addEventListener("click", async () => {
      ref.textContent = "Refreshing…";
      await onRefreshMacro(true);
    });
  }
  const sb = $("#perpScanBtn");
  if (sb) {
    sb.addEventListener("click", async () => {
      if (cstate.running) {
        await onCancelScan();
      } else {
        await onStartPerpScan();
      }
    });
  }
  $("#toggleMarketDetailsBtn")?.addEventListener("click", () => {
    ps.showMarketDetails = !ps.showMarketDetails;
    renderPerpMacroSection(ctx);
  });
  $$(".pp-coh-row[data-pgroup]").forEach((g) =>
    g.addEventListener("click", () => {
      const grp = g.dataset.pgroup;
      ps.filters.group = ps.filters.group === grp ? null : grp;
      const grpObj = (ps.macro?.perp_groups || []).find((x) => x.group === ps.filters.group);
      if (ps.filters.group && grpObj && !grpObj.recommended_count && ps.filters.tier === "recommended") {
        ps.filters.tier = "all";
        $$('[data-pfilter="tier"] button').forEach((b) => b.classList.toggle("on", b.dataset.v === "all"));
      }
      renderPerpMacroSection(ctx);
      renderPerpTable(ctx);
      $("#crashBoard")?.scrollIntoView({ behavior: "smooth", block: "start" });
    })
  );
}

// ---------- 2. Recommended Perpetuals Portfolio Book (Hero) ----------
export function renderPerpPortfolio(ctx) {
  const { cstate } = ctx;
  const el = $("#crashPortfolio");
  if (!el) return;
  const ps = cstate.perps;
  const pf = ps.scan?.summary?.portfolio;
  if (!pf) {
    el.innerHTML = "";
    return;
  }
  const cap = pf.capital_eur || ps.capitalEur || 200;
  if (!pf.positions?.length) {
    el.innerHTML = `<div class="pp-card pp-book-card">
      <div class="pp-book-top">
        <h2>Recommended Trades ${helpBtn("perp_book")}</h2>
        <span class="mini muted">Capital ${fmtEur(cap, 0)} · Budget ${fmtEur(pf.margin_budget_eur, 0)}</span>
      </div>
      <div class="muted">No perpetual contracts cleared the positive-expectancy Actionable bar in this scan. Staying flat or reviewing Watch candidates in the table below avoids negative-EV trades.</div>
    </div>`;
    return;
  }

  const segs = pf.positions
    .map((p) => {
      const w = Math.max(4, (p.margin_eur / cap) * 100);
      return `<div class="seg ${p.side}" style="width:${w}%" data-pjump="${esc(p.symbol)}" title="${esc(p.display)} (${p.side.toUpperCase()}) · Margin ${fmtEur(p.margin_eur)} @ ${p.leverage}x · EV ${fmtSignedEur(p.est_return_eur)}">${esc(p.display)} <small>${p.side === "long" ? "L" : "S"} ${p.margin_eur.toFixed(0)}€</small></div>`;
    })
    .join("");

  const cards = pf.positions
    .map((p) => {
      const row = (ps.rows || []).find((x) => String(x.symbol || "").toUpperCase() === String(p.symbol || "").toUpperCase());
      const rowPlan = (row?.plans || {})[p.side] || row?.recommended_plan;
      const score = p.score ?? row?.score;
      const tm = PERP_TIER_META[p.tier] || { label: p.tier, cls: "tt" };
      const held = derivHeldFor(ctx, p.symbol);
      const heldNote = held
        ? held.side === p.side
          ? `<span class="held-tag ${held.side}">OPEN ${held.side.toUpperCase()}</span>`
          : `<span class="conflict-tag">${icon("warn")} CONFLICTS ${held.side.toUpperCase()}</span>`
        : "";
      const pWin = Math.round(((p.p_win ?? rowPlan?.p_win ?? 0) * 100));
      const pLoss = Math.round(((p.p_loss ?? rowPlan?.p_loss ?? Math.max(0, 1 - pWin / 100 - 0.35)) * 100));
      const pTo = Math.max(0, 100 - pWin - pLoss);

      return `<article class="pp-bcard ${p.side}" data-pjump="${esc(p.symbol)}">
        <div class="pp-bcard-head">
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;min-width:0">
            <b style="font-size:14.5px">${esc(p.display)}</b>
            <span class="mini muted">${esc(p.name)}</span>
            ${sideBadgeHtml(p.side)}
            <span class="tier-pill ${tm.cls}">${esc(tm.label)}</span>
            ${heldNote}
          </div>
          ${score != null ? renderConvictionRing(score, p.tier, 32) : ""}
        </div>

        <div class="pp-map-box">
          <div style="display:flex;justify-content:space-between;font-size:10px;color:var(--faint)">
            <span>Price Map · Hold ${p.max_hold_h}h</span>
            <span>${p.rr}:1 R:R</span>
          </div>
          ${renderMiniTradeMap(p)}
        </div>

        <div>
          <div style="display:flex;justify-content:space-between;font-size:10.5px;color:var(--mute)">
            <span>Outcome Odds ${helpBtn("perp_odds")}</span>
            <span><b class="up">${pWin}%</b> win · ${pTo}% to · <span class="down">${pLoss}%</span> stop</span>
          </div>
          <div class="pp-prob-bar"><i class="w" style="width:${pWin}%"></i><i class="t" style="width:${pTo}%"></i><i class="l" style="width:${pLoss}%"></i></div>
        </div>

        <div class="pp-stat-4">
          <div><div class="k">Margin</div><div class="v">${fmtEur(p.margin_eur, 0)}</div><div class="s">${p.leverage}× lev</div></div>
          <div><div class="k">At Target</div><div class="v up">${fmtSignedEur(p.est_gain_eur, 1)}</div><div class="s">${fmtPx(p.target)}</div></div>
          <div><div class="k">At Stop</div><div class="v down">−${fmtEur(p.est_loss_eur, 1)}</div><div class="s">${fmtPx(p.stop)}</div></div>
          <div><div class="k">Expected EV</div><div class="v ${cls(p.est_return_eur)}">${fmtSignedEur(p.est_return_eur, 1)}</div><div class="s">${p.expected_r >= 0 ? "+" : ""}${p.expected_r}R</div></div>
        </div>

        <div style="display:flex;gap:5px;flex-wrap:wrap">
          <button type="button" class="mini-btn act-primary" data-pq-open="${esc(p.symbol)}" data-pq-side="${esc(p.side)}">${icon("bolt")}Quick Open + SL/TP</button>
          <button type="button" class="mini-btn" data-pmodal="${esc(p.symbol)}" data-pmode="open_perp" data-pside="${esc(p.side)}">Customize &amp; Chart →</button>
          <button type="button" class="mini-btn" data-pinspect="${esc(p.symbol)}">Inspect</button>
        </div>
      </article>`;
    })
    .join("");

  const warns = (pf.warnings || []).map((w) => `<div class="wk-note warn-t">${icon("warn")} ${esc(w)}</div>`).join("");
  const liveFree = cstate.portfolio?.derivatives?.connected ? cstate.portfolio.derivatives.account?.available_margin_eur : null;

  el.innerHTML = `<div class="pp-card pp-book-card">
    <div class="pp-book-top">
      <h2>Recommended Trades <span class="mini" style="font-weight:400">(${pf.long_count} Long · ${pf.short_count} Short · Avg ${pf.avg_leverage}×)</span> ${helpBtn("perp_book")}</h2>
      <span class="mini muted">Capital ${fmtEur(cap, 0)} · Max 30% combined stop cap</span>
    </div>

    <div class="pp-book-summary">
      <div>
        <div class="pp-alloc">${segs}<div class="free">${fmtEur(pf.free_margin_eur, 0)} free</div></div>
        <div style="display:flex;gap:14px;flex-wrap:wrap;margin-top:6px;font-size:11px;color:var(--mute)">
          <span>Margin <b>${fmtEur(pf.margin_used_eur, 0)} / ${fmtEur(pf.margin_budget_eur, 0)}</b></span>
          ${liveFree != null ? `<span>Kraken Free <b class="${liveFree < pf.margin_used_eur ? "warn-t" : "up"}">${fmtEur(liveFree, 0)}</b></span>` : ""}
          <span>Net Exposure <b class="${cls(pf.net_exposure_eur)}">${fmtSignedEur(pf.net_exposure_eur, 0)}</b></span>
          <span>Est. Return <b class="${cls(pf.total_ev_eur)}">${fmtSignedEur(pf.total_ev_eur, 1)}</b> (${fmtPct(pf.margin_expected_roi_pct, 1, true)} mgn)</span>
          ${pf.skipped?.length ? `<span class="muted" title="${esc(pf.skipped.map((s) => `${s.display}: ${s.reason}`).join("\n"))}">${pf.skipped.length} capped</span>` : ""}
        </div>
      </div>
      ${renderBookPayoffSvg(pf, cap)}
    </div>
    ${warns}
    <div class="pp-book-cards">${cards}</div>
  </div>`;

  $$("[data-pjump]", el).forEach((node) =>
    node.addEventListener("click", (e) => {
      if (e.target.closest("button")) return;
      jumpToPerpRow(ctx, node.dataset.pjump);
    })
  );
  $$("[data-pq-open]", el).forEach((btn) =>
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      quickOpenPerpBySymbol(ctx, btn.dataset.pqOpen, btn.dataset.pqSide);
    })
  );
  $$("[data-pmodal]", el).forEach((btn) =>
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      openPerpModalBySymbol(ctx, btn.dataset.pmodal, btn.dataset.pmode || "open_perp", btn.dataset.pside);
    })
  );
  $$("[data-pinspect]", el).forEach((btn) =>
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const sym = btn.dataset.pinspect;
      const inp = $("#pwbInput");
      if (inp) inp.value = sym;
      ctx.runPerpResearch(sym);
      $("#crashWorkbench")?.scrollIntoView({ behavior: "smooth", block: "start" });
    })
  );
}

function jumpToPerpRow(ctx, sym) {
  const ps = ctx.cstate.perps;
  ps.filters = { tier: "all", cls: "any", group: null, q: "" };
  const sIn = $("#perpTableSearch");
  if (sIn) sIn.value = "";
  $$('[data-pfilter="tier"] button').forEach((b) => b.classList.toggle("on", b.dataset.v === "all"));
  $$('[data-pfilter="cls"] button').forEach((b) => b.classList.toggle("on", b.dataset.v === "any"));
  ps.open.add(sym);
  renderPerpTable(ctx);
  document.querySelector(`#crashRows tr[data-psym="${sym}"]`)?.scrollIntoView({ behavior: "smooth", block: "center" });
}

// ---------- 3. Perpetuals Research Workbench ----------
export function renderPerpWorkbench(ctx) {
  const { cstate, runPerpResearch } = ctx;
  const el = $("#crashWorkbench");
  if (!el) return;
  const ps = cstate.perps;
  const r = ps.research;
  const quickBtns = QUICK_PERPS.map(
    (t) => `<button type="button" class="wb-quick ${r?.display === t ? "on" : ""}" data-pqsym="${esc(t)}">${esc(t)}</button>`
  ).join("");

  let bodyHtml = "";
  if (ps.researchLoading) {
    bodyHtml = `<div class="wb-loading">Pulling 1d/4h/1h candles, live mark/funding/OI, cross-exchange positioning, fundamentals, and sizing LONG &amp; SHORT plans…</div>`;
  } else if (ps.researchError) {
    bodyHtml = `<div class="wb-err">${esc(ps.researchError)}</div>`;
  } else if (r) {
    bodyHtml = renderPerpDossierHtml(ctx, r);
  }

  el.innerHTML = `
    <div class="pp-wb-bar">
      <b style="font-size:12.5px">Inspect Contract</b>
      <form class="pp-wb-form" id="pwbForm">
        <input type="text" id="pwbInput" list="perpCatalogList" placeholder="Symbol (BTC, PF_XBTUSD, NVDAx, SOL, XAU…)" value="${esc(r?.display || "")}" autocomplete="off" />
        <datalist id="perpCatalogList"></datalist>
        <button type="submit" class="mini-btn act-primary" style="padding:5px 12px">Analyze</button>
      </form>
      <div class="pp-wb-quicks">${quickBtns}</div>
    </div>
    ${bodyHtml}
  `;
  updatePerpCatalogDatalist(cstate.perps.catalog);

  $("#pwbForm").addEventListener("submit", (e) => {
    e.preventDefault();
    runPerpResearch($("#pwbInput").value);
  });
  $$(".wb-quick", el).forEach((b) =>
    b.addEventListener("click", () => {
      $("#pwbInput").value = b.dataset.pqsym;
      runPerpResearch(b.dataset.pqsym);
    })
  );
  if (r && !ps.researchLoading) {
    hydratePerpDossier(ctx, r);
  }
}

export function updatePerpCatalogDatalist(catalog) {
  const dl = $("#perpCatalogList");
  if (!dl) return;
  dl.innerHTML = (catalog || [])
    .slice(0, 400)
    .map((c) => `<option value="${esc(c.display)}">${esc(c.symbol)} · ${esc(c.name)} (${esc(c.asset_class)}, max ${c.max_leverage}x)</option>`)
    .join("");
}

function renderPerpPillarBars(pillars) {
  const p = pillars || {};
  const items = [
    ["dislocation", "Dislocation", "16%"],
    ["positioning", "Positioning", "24%"],
    ["technical", "Technicals", "22%"],
    ["fundamentals", "Quality", "10%"],
    ["empirical", "Backtest", "10%"],
    ["catalysts", "Catalysts", "8%"],
    ["execution", "Liquidity", "10%"],
  ];
  return `<div class="pp-pillars">${items
    .map(([k, lbl, w]) => {
      const obj = p[k] || {};
      const v = typeof obj === "number" ? obj : obj.score ?? 0;
      const bias = typeof obj === "object" ? obj.bias ?? 0 : 0;
      const barCol = v >= 68 ? "var(--up)" : v >= 45 ? "var(--warn)" : "var(--down)";
      const dirTag =
        k === "execution"
          ? `<span class="p-dir muted">liq</span>`
          : bias >= 0.12
            ? `<span class="p-dir up">↑L</span>`
            : bias <= -0.12
              ? `<span class="p-dir down">↓S</span>`
              : `<span class="p-dir muted">·</span>`;
      return `<div class="pp-p-row" title="Weight ${w}">
        <span class="mini">${lbl}</span>
        ${dirTag}
        <span class="pp-p-track"><i style="width:${Math.min(100, v)}%;background:${barCol}"></i></span>
        <b style="text-align:right">${Number(v).toFixed(0)}</b>
      </div>`;
    })
    .join("")}</div>`;
}

function renderLongVsShortBarsHtml(r, activeSide) {
  const pl = (r.plans || {}).long;
  const ps = (r.plans || {}).short;
  if (!pl && !ps) return "";
  const oppSide = activeSide === "long" ? "short" : "long";
  const hasOpp = Boolean((r.plans || {})[oppSide]);
  const maxEv = Math.max(5, Math.abs(pl?.ev_eur || 0), Math.abs(ps?.ev_eur || 0));

  const row = (sd, plan) => {
    if (!plan) return "";
    const ev = Number(plan.ev_eur || 0);
    const w = Math.min(48, Math.max(4, (Math.abs(ev) / maxEv) * 48));
    const left = ev >= 0 ? "50%" : `${50 - w}%`;
    const isViewing = sd === activeSide;
    return `<div class="pp-cmp-row ${isViewing ? "" : "muted"}">
      <span>${sideBadgeHtml(sd)}</span>
      <div class="pp-div-track" title="${esc(plan.strategy_label || "")} · Win ${(plan.p_win * 100).toFixed(0)}% · ${fmtEur(plan.margin_eur)} @ ${plan.leverage}×">
        <span class="pp-div-zero"></span>
        <span class="pp-div-fill" style="left:${left};width:${w}%;background:${ev >= 0 ? "var(--up)" : "var(--down)"}"></span>
      </div>
      <b class="num ${cls(ev)}">${fmtSignedEur(ev)}</b>
    </div>`;
  };

  return `<div class="pp-subbox">
    <div class="pp-card-head" style="margin-bottom:6px">
      <span class="lbl">Long vs. Short EV ${helpBtn("perp_ev")}</span>
      ${hasOpp ? `<button type="button" class="mini-btn" data-toggle-side="${esc(r.symbol)}" data-next-side="${oppSide}">View ${oppSide.toUpperCase()}</button>` : ""}
    </div>
    <div class="pp-cmp-grid">
      ${row("long", pl)}
      ${row("short", ps)}
    </div>
  </div>`;
}

function renderPillarsAndLsHtml(ctx, r, activeSide) {
  const cat = r.catalysts || {};
  const nar = r.narrative || {};
  const chips = [
    ...(cat.bull_cues || []).map((c) => ({ ok: true, label: c.label, detail: c.detail })),
    ...(cat.red_flags || []).map((f) => ({ ok: false, label: f.label, detail: f.detail })),
  ];
  if (!chips.length) {
    (nar.bull_points || []).slice(0, 2).forEach((t) => chips.push({ ok: true, label: t, detail: t }));
    (nar.bear_points || []).slice(0, 2).forEach((t) => chips.push({ ok: false, label: t, detail: t }));
  }

  const chipsHtml = chips.length
    ? `<div class="pp-sig-chips">${chips
        .slice(0, 6)
        .map(
          (c) =>
            `<span class="pp-sig-chip ${c.ok ? "pro" : "con"}" title="${esc(c.detail || c.label)}">${c.ok ? icon("check") : icon("close")} ${esc(c.label)}</span>`
        )
        .join("")}</div>`
    : "";

  const deepHtml = r.deep_web
    ? `<div class="deep" style="margin-top:8px">
        <h4>Live Web Deep-Dive (${esc(r.deep_web.verdict || r.deep_web.structural_risk || "checked")})</h4>
        <p>${esc(r.deep_web.summary || r.deep_web.dip_verdict || "")}</p>
        ${(r.deep_web.fresh_catalysts || r.deep_web.fresh_findings || []).length ? `<ul>${(r.deep_web.fresh_catalysts || r.deep_web.fresh_findings).map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}
        ${(r.deep_web.sources || []).length ? `<div class="src">Sources: ${r.deep_web.sources.slice(0, 5).map((u) => `<a href="${esc(u.url)}" target="_blank" rel="noopener">${esc(u.title || "source")}</a>`).join(" · ")}</div>` : ""}
      </div>`
    : "";

  return `
    <div style="display:flex;flex-direction:column;gap:8px">
      <div class="pp-subbox">
        <div class="pp-card-head" style="margin-bottom:7px">
          <span class="lbl">7-Pillar Score ${helpBtn("perp_pillars")}</span>
          <b>${r.score}/100</b>
        </div>
        ${renderPerpPillarBars(r.pillars)}
      </div>

      ${renderLongVsShortBarsHtml(r, activeSide)}

      ${chipsHtml}

      <details class="pp-thesis-fold" ${r.deep_web ? "open" : ""}>
        <summary>Read full thesis &amp; drivers</summary>
        <div class="pp-thesis-body">
          ${nar.headline ? `<div><b>${esc(nar.headline)}</b></div>` : ""}
          ${nar.thesis ? `<p>${esc(nar.thesis)}</p>` : ""}
          ${nar.entry_strategy ? `<div class="why" style="margin:6px 0 8px"><b>Execution Plan:</b> ${esc(nar.entry_strategy)}</div>` : ""}
          <div class="cases" style="margin-bottom:0">
            <div class="bull"><h4>Bullish / Long drivers</h4><ul>${(nar.bull_points || []).map((x) => `<li>${esc(x)}</li>`).join("") || "<li class='muted'>None flagged</li>"}</ul></div>
            <div class="bear"><h4>Bearish / Short &amp; risk drivers</h4><ul>${(nar.bear_points || []).map((x) => `<li>${esc(x)}</li>`).join("") || "<li class='muted'>None flagged</li>"}</ul></div>
          </div>
          ${deepHtml}
        </div>
      </details>
    </div>
  `;
}

function findPerpRowBySym(ctx, sym) {
  const symU = String(sym || "").toUpperCase();
  const ps = ctx.cstate.perps;
  if (ps.research && String(ps.research.symbol || "").toUpperCase() === symU) return ps.research;
  return (ps.rows || []).find((x) => String(x.symbol || "").toUpperCase() === symU);
}

function quickOpenPerpBySymbol(ctx, sym, sideOverride = null) {
  const r = findPerpRowBySym(ctx, sym);
  const bookCard = !r ? (ctx.cstate.perps.scan?.summary?.portfolio?.positions || []).find((x) => String(x.symbol || "").toUpperCase() === String(sym || "").toUpperCase()) : null;
  const side = (sideOverride || ctx.cstate.perps.sideView[sym] || (r?.recommended_side && r.recommended_side !== "none" ? r.recommended_side : r?.best_side) || bookCard?.side || "long").toLowerCase();
  const plan = (r?.plans || {})[side] || r?.recommended_plan || bookCard;
  if (!plan || !plan.qty) return;
  ctx.onQuickExecute?.(
    "/api/trade/deriv/open",
    {
      symbol: r?.symbol || bookCard?.symbol || sym,
      side,
      size: plan.qty,
      order_type: "mkt",
      leverage: plan.leverage,
      stop_loss: plan.stop,
      take_profit: plan.target,
      trigger_signal: "mark",
    },
    { label: `Open ${r?.display || bookCard?.display || sym} ${side.toUpperCase()} (${plan.leverage}x) + SL/TP` }
  );
}

function openPerpModalBySymbol(ctx, sym, mode = "open_perp", sideOverride = null) {
  const r = findPerpRowBySym(ctx, sym);
  const bookCard = !r ? (ctx.cstate.perps.scan?.summary?.portfolio?.positions || []).find((x) => String(x.symbol || "").toUpperCase() === String(sym || "").toUpperCase()) : null;
  const held = derivHeldFor(ctx, sym);
  const side = (sideOverride || ctx.cstate.perps.sideView[sym] || (mode === "protect" && held ? held.side : null) || (r?.recommended_side && r.recommended_side !== "none" ? r.recommended_side : r?.best_side) || bookCard?.side || "long").toLowerCase();
  const plan = (r?.plans || {})[side] || r?.recommended_plan || bookCard;
  ctx.onOpenTradeModal?.({
    venue: "derivatives",
    symbol: r?.symbol || bookCard?.symbol || sym,
    mode,
    side,
    defaults: mode === "protect" ? {} : {
      entry: plan?.entry,
      stop_loss: plan?.stop,
      take_profit: plan?.target,
      margin_eur: plan?.margin_eur,
      leverage: plan?.leverage,
    },
  });
}

export function renderPerpTicketHtml(r, sideOverride = null) {
  const plans = r.plans || {};
  const side = sideOverride || (r.recommended_side && r.recommended_side !== "none" ? r.recommended_side : r.best_side) || "long";
  const p = plans[side] || r.recommended_plan;
  if (!p) {
    return `<div class="pp-subbox"><p class="muted" style="margin:0">${esc(r.tier_reason || "No perpetual plan available for this contract.")}</p></div>`;
  }
  const oppSide = side === "long" ? "short" : "long";
  const hasOpp = Boolean(plans[oppSide]);
  const pLossPct = (p.p_loss * 100).toFixed(0);
  const pWinPct = (p.p_win * 100).toFixed(0);
  const pToPct = (p.p_timeout * 100).toFixed(0);

  return `<div class="pp-subbox" style="margin-top:8px">
    <div class="pp-card-head" style="margin-bottom:3px">
      <span class="lbl">${sideBadgeHtml(side)} Outcome Odds ${helpBtn("perp_odds")}</span>
      <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
        <span><b>${pWinPct}%</b> target · <b>${pToPct}%</b> to · <b>${pLossPct}%</b> stop</span>
        ${hasOpp ? `<button type="button" class="mini-btn" data-toggle-side="${esc(r.symbol)}" data-next-side="${oppSide}">View ${oppSide.toUpperCase()}</button>` : ""}
      </div>
    </div>
    <div class="pp-prob-bar"><i class="w" style="width:${pWinPct}%"></i><i class="t" style="width:${pToPct}%"></i><i class="l" style="width:${pLossPct}%"></i></div>
    <div style="display:flex;flex-wrap:wrap;gap:6px 12px;font-size:10.5px;color:var(--faint);margin-top:4px">
      <span>Entry <b>${fmtPx(p.entry)}</b></span>
      <span>Stop <b class="down">${fmtPx(p.stop)}</b></span>
      <span>Target <b class="up">${fmtPx(p.target)}</b> (${p.rr}:1)</span>
      <span>Liq <b>${fmtPx(p.liquidation)}</b> (${p.liq_buffer_ratio}×)</span>
      <span>Hold <b>${p.max_hold_h}h</b></span>
    </div>

    <div class="pp-stat-4" style="margin-top:8px">
      <div><div class="k">Margin</div><div class="v">${fmtEur(p.margin_eur)}</div><div class="s">${p.leverage}× · ${p.qty} qty</div></div>
      <div><div class="k">At Target</div><div class="v up">${fmtSignedEur(p.profit_at_target_eur, 1)}</div><div class="s">${fmtPct(p.roi_at_target_pct, 0, true)} mgn</div></div>
      <div><div class="k">At Stop</div><div class="v down">−${fmtEur(p.max_loss_eur, 1)}</div><div class="s">${p.risk_pct_of_capital}% cap</div></div>
      <div><div class="k">Expected EV</div><div class="v ${cls(p.ev_eur)}">${fmtSignedEur(p.ev_eur)}</div><div class="s">${p.expected_r >= 0 ? "+" : ""}${p.expected_r}R · cost ${p.cost_pct}%</div></div>
    </div>

    ${
      r.inst?.region_ok !== false
        ? `<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:8px">
            <button type="button" class="mini-btn act-primary" data-pq-open="${esc(r.symbol)}" data-pq-side="${esc(side)}">${icon("bolt")}Quick Open ${side.toUpperCase()} (${p.leverage}×) + SL/TP</button>
            <button type="button" class="mini-btn" data-pmodal="${esc(r.symbol)}" data-pmode="open_perp" data-pside="${esc(side)}">Customize &amp; Chart →</button>
          </div>`
        : `<div class="restricted" style="margin-top:8px;margin-left:0">Not tradeable in current region</div>`
    }
  </div>`;
}

function renderPerpDossierHtml(ctx, r) {
  const { cstate } = ctx;
  const ps = cstate.perps;
  const cm = r.crash_metrics || {};
  const pos = r.pos || {};
  const inst = r.inst || {};
  const tm = PERP_TIER_META[r.tier] || { label: r.tier, fullLabel: r.tier, cls: "ne" };
  const hasGemini = Boolean(cstate.status?.keys?.gemini);
  const inCmp = ps.compare.some((x) => x.symbol === r.symbol);
  const activeSide = ps.sideView[r.symbol] || (r.recommended_side && r.recommended_side !== "none" ? r.recommended_side : r.best_side);
  const held = derivHeldFor(ctx, r.symbol);
  const conflictBanner =
    held && r.recommended_side && r.recommended_side !== "none" && r.recommended_side !== held.side
      ? ` <span class="conflict-tag">${icon("warn")} OPPOSES YOUR ${held.side.toUpperCase()}</span>`
      : "";
  const heldBanner = held
    ? `<div class="my-pos-banner pp-held-strip">
        <div>
          <b>Your Open Kraken Perpetual</b> · <span class="side ${held.side}">${held.side.toUpperCase()}</span> ${held.leverage}× · Size ${held.size} (${fmtEur(held.notional_eur, 0)})
          · Entry ${fmtPx(held.entry_price)} · P&amp;L <b class="${cls(held.unrealized_pnl_eur)}">${fmtSignedEur(held.unrealized_pnl_eur)} (${fmtPct(held.roe_pct, 1, true)})</b>
          · ${held.has_stop_loss ? `SL ${fmtPx(held.stop_loss_price)}` : `<span class="down">No Stop</span>`} · Liq ${held.dist_to_liq_pct ?? "–"}%
          · Health <b>${held.health_score ?? "–"}/100</b> <span class="action-pill ${esc(held.action || "hold")}">${esc(held.action_label || "HOLD")}</span>${conflictBanner}
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap">
          <button type="button" class="mini-btn act-primary" data-pmodal="${esc(r.symbol)}" data-pmode="protect" data-pside="${esc(held.side)}">SL/TP &amp; Chart →</button>
          <button type="button" class="mini-btn" id="pwbOpenPfBtn">Manage in Portfolio →</button>
        </div>
      </div>`
    : "";

  return `<div class="pp-dossier">
    ${heldBanner}
    <div class="pp-dhead">
      <div>
        <div class="pp-d-id">
          <span class="pp-d-sym">${esc(r.display)}</span>
          <span class="mini">${esc(r.name)} (${esc(r.symbol)})</span>
          ${sideBadgeHtml(r.recommended_side, r.recommended_side === "none" ? `NO EDGE (lean ${r.best_side?.toUpperCase()})` : r.recommended_side.toUpperCase())}
          <span class="tier-pill ${tm.cls}">${esc(tm.fullLabel || tm.label)}</span>
          <span class="arch-pill">${esc(r.archetype)}</span>
          ${!inst.region_ok ? `<span class="restricted">Not tradeable in region</span>` : ""}
        </div>
        <div class="mini muted" style="margin-top:3px">
          ${esc(r.group)} · Max ${inst.max_leverage}× · Mark <b>${fmtPx(cm.price)}</b> (<span class="${cls(cm.ret_24h)}">${fmtPct(cm.ret_24h, 1, true)}</span> 24h)
          · 7d <b class="${cls(cm.ret_7d)}">${fmtPct(cm.ret_7d, 1, true)}</b> · Fund <b class="${cls(-(pos.kraken_funding_8h_pct || 0))}">${fmtPct(pos.kraken_funding_8h_pct, 4, true)}/8h</b>
          · Vol <b>${fmtBigUsd(r.tk?.volume_usd)}</b>${r.from_cache ? ` · cached` : ""}
        </div>
      </div>
      <div class="pp-d-acts">
        ${renderConvictionRing(r.score, r.tier, 42)}
        <button type="button" class="ghost" id="pwbCmpBtn">${inCmp ? `${icon("check")}Comparing` : "+ Compare"}</button>
        <button type="button" class="ghost" id="pwbRefreshBtn">${icon("refresh")}Refresh</button>
        ${hasGemini ? `<button type="button" class="ghost" id="pwbAiBtn">${icon("spark")}AI Web Deep-Dive</button>` : ""}
        <button type="button" class="ghost" id="pwbCloseBtn" title="Close dossier">${icon("close")}</button>
      </div>
    </div>

    <div class="pp-d-grid">
      <div>${renderPillarsAndLsHtml(ctx, r, activeSide)}</div>
      <div>
        <div class="pp-chart-card">
          <div class="pp-chart-top">
            <span><b>${esc(r.display)}</b> · <span style="color:#6ea8fe">SMA20</span> · <span style="color:#f0b429">50</span> · <span style="color:#c084fc">200</span></span>
            <span class="pp-hud" id="pwbHud_${esc(r.symbol)}">Hover candles for OHLC</span>
            <div class="chips" id="pwbTfChips">
              ${["4h", "1d"].map((tf) => `<button type="button" data-ptf="${tf}" class="${ps.researchChartTf === tf ? "on" : ""}">${tf.toUpperCase()}</button>`).join("")}
            </div>
          </div>
          <svg class="pp-candle-svg" id="pwbChart_${esc(r.symbol)}"></svg>
        </div>
        <div id="pwbTicketSlot">${renderPerpTicketHtml(r, activeSide)}</div>
      </div>
    </div>

    <div class="pp-tabs" id="pwbTabs">
      <div class="pp-tabbar">
        ${[
          ["derivs", "Positioning"],
          ["tech", "Technicals & Backtest"],
          ["fund", "Fundamentals"],
          ["news", `News (${(r.news || []).length})`],
          ["specs", "Kraken Specs"],
        ]
          .map(([k, lbl]) => `<button type="button" data-pwbtab="${k}" class="${ps.researchTab === k ? "on" : ""}">${lbl}</button>`)
          .join("")}
      </div>
      <div class="pp-tabpane" id="pwbTabPane">${renderPerpWorkbenchTab(r, ps.researchTab)}</div>
    </div>
  </div>`;
}

function hydratePerpDossier(ctx, r) {
  const { cstate, runPerpResearch } = ctx;
  const ps = cstate.perps;
  drawPerpChart(`pwbChart_${r.symbol}`, r, ps.researchChartTf, ps.sideView[r.symbol]);
  $("#pwbOpenPfBtn")?.addEventListener("click", () => {
    ctx.onOpenPortfolioPosition?.(r.symbol, "derivatives");
  });
  $$(".my-pos-banner [data-pmodal]").forEach((b) =>
    b.addEventListener("click", () => openPerpModalBySymbol(ctx, b.dataset.pmodal, b.dataset.pmode || "protect", b.dataset.pside))
  );
  $("#pwbCloseBtn")?.addEventListener("click", () => {
    ps.research = null;
    renderPerpWorkbench(ctx);
  });
  $("#pwbRefreshBtn")?.addEventListener("click", () => runPerpResearch(r.symbol, { refresh: true }));
  $("#pwbAiBtn")?.addEventListener("click", () => runPerpResearch(r.symbol, { refresh: true, ai: true }));
  $("#pwbCmpBtn")?.addEventListener("click", () => {
    togglePerpCompare(ctx, r);
    renderPerpWorkbench(ctx);
  });
  $$("#pwbTfChips button").forEach((b) =>
    b.addEventListener("click", () => {
      ps.researchChartTf = b.dataset.ptf;
      $$("#pwbTfChips button").forEach((x) => x.classList.toggle("on", x === b));
      drawPerpChart(`pwbChart_${r.symbol}`, r, ps.researchChartTf, ps.sideView[r.symbol]);
    })
  );
  $$("#pwbTabs .pp-tabbar button").forEach((b) =>
    b.addEventListener("click", () => {
      ps.researchTab = b.dataset.pwbtab;
      $$("#pwbTabs .pp-tabbar button").forEach((x) => x.classList.toggle("on", x === b));
      $("#pwbTabPane").innerHTML = renderPerpWorkbenchTab(r, ps.researchTab);
    })
  );

  const dossierEl = $(".pp-dossier", $("#crashWorkbench"));
  dossierEl?.addEventListener("click", (e) => {
    const qBtn = e.target.closest("[data-pq-open]");
    if (qBtn) {
      e.stopPropagation();
      quickOpenPerpBySymbol(ctx, qBtn.dataset.pqOpen, qBtn.dataset.pqSide);
      return;
    }
    const mBtn = e.target.closest("[data-pmodal]");
    if (mBtn && !mBtn.closest(".my-pos-banner")) {
      e.stopPropagation();
      openPerpModalBySymbol(ctx, mBtn.dataset.pmodal, mBtn.dataset.pmode || "open_perp", mBtn.dataset.pside);
      return;
    }
    const sideBtn = e.target.closest("[data-toggle-side]");
    if (sideBtn) {
      e.stopPropagation();
      ps.sideView[r.symbol] = sideBtn.dataset.nextSide;
      renderPerpWorkbench(ctx);
    }
  });
}

function renderPerpWorkbenchTab(r, tab) {
  const pos = r.pos || {};
  const cm = r.crash_metrics || {};
  const tech = r.tech || {};
  const inst = r.inst || {};
  const cg = r.cg || {};
  const dl = r.dl || {};
  const eqS = r.equity_summary || {};
  const eqF = r.equity_financials || {};
  const eqSc = r.equity_score || {};

  if (tab === "derivs") {
    return `<div class="cols2">
      <table class="kv">
        <tr><th>Cross-Exchange Funding &amp; OI ${helpBtn("perp_funding")} ${helpBtn("perp_oi")}</th><th class="num">Value</th></tr>
        <tr><td class="muted">Kraken Funding (8h / APR)</td><td class="num">${fmtPct(pos.kraken_funding_8h_pct, 4, true)} / ${fmtPct(pos.kraken_funding_apr_pct, 1, true)}</td></tr>
        <tr><td class="muted">Kraken Predicted 8h Funding</td><td class="num">${fmtPct(pos.kraken_predicted_8h_pct, 4, true)}</td></tr>
        <tr><td class="muted">Cross-Venue Avg Funding (8h)</td><td class="num">${fmtPct(pos.cross_funding_8h_pct, 4, true)} (${esc((pos.venues || []).join(", ") || "Kraken only")})</td></tr>
        <tr><td class="muted">Open Interest (Kraken / All Venues)</td><td class="num">${fmtBigUsd(pos.oi_usd_kraken)} / <b>${fmtBigUsd(pos.oi_usd_total)}</b></td></tr>
        <tr><td class="muted">OI Change (4h / 24h)</td><td class="num">${fmtPct(pos.oi_change_4h_pct, 1, true)} / ${fmtPct(pos.oi_change_24h_pct, 1, true)}</td></tr>
        <tr><td class="muted">Mark vs Index Premium</td><td class="num">${fmtPct(pos.premium_pct, 3, true)}</td></tr>
      </table>
      <div>
        <table class="kv">
          <tr><th>Crowding &amp; Flow</th><th class="num">Value</th></tr>
          <tr><td class="muted">Retail L/S Accounts Ratio (% Long)</td><td class="num">${pos.ls_ratio_accounts ? `${pos.ls_ratio_accounts} (${pos.long_accounts_pct ?? "–"}% L)` : "–"}</td></tr>
          <tr><td class="muted">Top Traders L/S Positions Ratio</td><td class="num">${pos.ls_ratio_top_positions ?? "–"}</td></tr>
          <tr><td class="muted">Taker Buy/Sell Ratio (6h)</td><td class="num">${pos.taker_buy_sell_6h ?? "–"}</td></tr>
          <tr><td class="muted">Composite Positioning Score</td><td class="num ${cls(pos.score)}"><b>${pos.score != null ? (pos.score > 0 ? "+" : "") + pos.score : "–"}</b></td></tr>
        </table>
        ${(pos.notes || []).length ? `<ul class="notes">${pos.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul>` : ""}
      </div>
    </div>`;
  }

  if (tab === "tech") {
    const tfs = tech.timeframes || {};
    const bt = r.crash_backtest || {};
    return `<div class="cols2">
      <div>
        <table class="kv">
          <tr><th>TF</th><th class="num">Trend</th><th class="num">Mom</th><th class="num">RSI</th><th class="num">ADX</th><th class="num">ATR%</th><th class="num">Dist EMA20</th></tr>
          ${Object.entries(tfs)
            .map(([tf, s]) => `<tr><td><b>${tf}</b></td><td class="num ${cls(s.trend_score)}">${s.trend_score}</td><td class="num ${cls(s.momentum_score)}">${s.momentum_score}</td><td class="num">${s.rsi ?? "–"}</td><td class="num">${s.adx ?? "–"}</td><td class="num">${fmtPct(s.atr_pct, 2)}</td><td class="num">${s.dist_ema20_atr ?? "–"} ATR</td></tr>`)
            .join("")}
        </table>
        <table class="kv" style="margin-top:10px">
          <tr><td class="muted">Support Levels</td><td class="num">${(cm.support || []).slice(0, 3).map(fmtPx).join(" · ") || "–"}</td></tr>
          <tr><td class="muted">Resistance Levels</td><td class="num">${(cm.resistance || []).slice(0, 3).map(fmtPx).join(" · ") || "–"}</td></tr>
          <tr><td class="muted">Vol Expansion (14d / 30d)</td><td class="num">${fmtPct(cm.ann_vol_14d, 0)} / ${fmtPct(cm.ann_vol_30d, 0)} (${cm.vol_expansion_ratio ?? "–"}×)</td></tr>
        </table>
      </div>
      <div>
        <h4 class="mini muted" style="margin:0 0 6px">4h Crash-Regime Setup Backtests (Own History, 2:5 ATR)</h4>
        <table class="kv">
          <tr><th>Setup : Side</th><th class="num">Trades</th><th class="num">Win %</th><th class="num">Avg R</th><th class="num">Now</th></tr>
          ${Object.entries(bt)
            .map(([k, s]) => `<tr><td>${esc(k)}</td><td class="num">${s.n}</td><td class="num">${(s.win_rate * 100).toFixed(0)}%</td><td class="num ${cls(s.expectancy_r)}">${s.expectancy_r >= 0 ? "+" : ""}${s.expectancy_r}R</td><td class="num">${s.active ? "<span class='up'>ACTIVE</span>" : "–"}</td></tr>`)
            .join("")}
        </table>
      </div>
    </div>`;
  }

  if (tab === "fund") {
    if (eqSc.score != null || eqF.latest_revenue != null) {
      const vm = eqSc.valuation_metrics || {};
      return `<div class="cols2">
        <table class="kv">
          <tr><th>Equity Fundamentals (${esc(inst.equity_ticker || r.display)})</th><th class="num">Value</th></tr>
          <tr><td class="muted">Sector / Market Cap</td><td class="num">${esc(eqS.sector || "–")} · ${fmtBigUsd(eqS.market_cap)}</td></tr>
          <tr><td class="muted">Equity Score (Quality / Val)</td><td class="num">${eqSc.score ?? "–"}/100 (${eqSc.pillars?.quality ?? "–"} / ${eqSc.pillars?.valuation ?? "–"})</td></tr>
          <tr><td class="muted">Revenue YoY / Gross / FCF Margin</td><td class="num">${fmtPct(eqF.rev_growth_yoy_pct, 1, true)} / ${fmtPct(eqF.gross_margin_pct, 1)} / ${fmtPct(eqF.fcf_margin_pct, 1)}</td></tr>
          <tr><td class="muted">Net Cash (Cash − Debt)</td><td class="num ${cls(eqF.net_cash)}">${fmtBigUsd(eqF.net_cash)}</td></tr>
        </table>
        <table class="kv">
          <tr><th>Wall Street Valuation</th><th class="num">Value</th></tr>
          <tr><td class="muted">Trailing / Forward P/E</td><td class="num">${vm.pe_trailing ?? "–"}× / ${vm.pe_forward ?? "–"}×</td></tr>
          <tr><td class="muted">Street Target (Low / Mean)</td><td class="num">${fmtPx(vm.target_low)} / <b>${fmtPx(vm.target_mean)}</b> (${fmtPct(vm.upside_mean_pct, 1, true)})</td></tr>
          <tr><td class="muted">Next Earnings</td><td class="num">${r.upcoming_earnings ? `${r.upcoming_earnings.date} (${r.upcoming_earnings.days_away}d)` : "None in 21d"}</td></tr>
        </table>
      </div>`;
    }
    if (cg.market_cap || dl.tvl) {
      return `<div class="cols2">
        <table class="kv">
          <tr><th>CoinGecko Tokenomics</th><th class="num">Value</th></tr>
          <tr><td class="muted">Rank / Market Cap</td><td class="num">#${cg.rank ?? "–"} · ${fmtBigUsd(cg.market_cap)}</td></tr>
          <tr><td class="muted">FDV / Circulating Ratio</td><td class="num">${fmtBigUsd(cg.fdv)} · ${cg.circulating_ratio != null ? (cg.circulating_ratio * 100).toFixed(0) + "%" : "–"}</td></tr>
          <tr><td class="muted">From ATH</td><td class="num down">${fmtPct(cg.ath_change_pct, 1)}</td></tr>
        </table>
        <table class="kv">
          <tr><th>DeFiLlama TVL</th><th class="num">Value</th></tr>
          <tr><td class="muted">Protocol</td><td class="num">${esc(dl.protocol || "–")} (${esc(dl.category || "–")})</td></tr>
          <tr><td class="muted">Total Value Locked</td><td class="num">${fmtBigUsd(dl.tvl)}</td></tr>
          <tr><td class="muted">TVL Change (1d / 7d)</td><td class="num">${fmtPct(dl.tvl_change_1d, 1, true)} / ${fmtPct(dl.tvl_change_7d, 1, true)}</td></tr>
        </table>
      </div>`;
    }
    return `<p class="muted">Macro / Commodity / FX / Pre-IPO perpetual contract — evaluated via Kraken Futures price action, volatility regime, cross-market positioning, and live macro news.</p>`;
  }

  if (tab === "news") {
    const items = r.news || [];
    if (!items.length) return `<p class="muted">No recent matched headlines.</p>`;
    return `<ul class="news">${items
      .map((n) => {
        const v = n.lex ?? 0;
        const c = v > 0.15 ? "pos" : v < -0.15 ? "neg" : "neu";
        const lbl = v > 0.15 ? "bullish" : v < -0.15 ? "bearish" : "neutral";
        return `<li><span class="age">${ago(n.ts)} ago</span><span><a href="${esc(n.url)}" target="_blank" rel="noopener">${esc(n.title)}</a>${(n.tags || []).length ? `<span class="tags">${esc(n.tags.join(" · "))}</span>` : ""}<br><span class="src">${esc(n.source)}</span></span><span class="sent ${c}">${lbl}</span></li>`;
      })
      .join("")}</ul>`;
  }

  return `<table class="kv">
    <tr><th>Kraken Futures Contract Specification</th><th class="num">Value</th></tr>
    <tr><td class="muted">Contract Symbol / Base</td><td class="num"><b>${esc(r.symbol)}</b> (${esc(inst.base)})</td></tr>
    <tr><td class="muted">Category / Effective Class</td><td class="num">${esc(inst.category)} / ${esc(r.effective_asset_class)}</td></tr>
    <tr><td class="muted">Region Eligibility</td><td class="num">${inst.region_ok ? "<span class='up'>Eligible</span>" : "<span class='down'>Restricted</span>"} (${esc((inst.platforms || []).join(", "))})</td></tr>
    <tr><td class="muted">Max Leverage / Initial / Maint Margin</td><td class="num">${inst.max_leverage}× / ${((inst.initial_margin || 0) * 100).toFixed(1)}% / ${((inst.maint_margin || 0) * 100).toFixed(2)}%</td></tr>
    <tr><td class="muted">Min Order Qty / Tick Size</td><td class="num">${inst.min_qty} / ${inst.tick_size}</td></tr>
    <tr><td class="muted">Listed Since</td><td class="num">${esc((inst.opening_date || "").slice(0, 10) || "–")}</td></tr>
  </table>`;
}

// ---------- 4. Side-by-Side Perps Comparison Tray ----------
function togglePerpCompare(ctx, rec) {
  const cmp = ctx.cstate.perps.compare;
  const idx = cmp.findIndex((x) => x.symbol === rec.symbol);
  if (idx >= 0) cmp.splice(idx, 1);
  else {
    if (cmp.length >= 3) cmp.shift();
    cmp.push(rec);
  }
  renderPerpCompareTray(ctx);
}

export function renderPerpCompareTray(ctx) {
  const el = $("#crashCompare");
  if (!el) return;
  const cols = ctx.cstate.perps.compare;
  if (!cols.length) {
    el.hidden = true;
    el.innerHTML = "";
    return;
  }
  el.hidden = false;
  const metricRows = [
    ["Call · Tier", (r) => `${sideBadgeHtml(r.recommended_side)} <span class="tier-pill ${(PERP_TIER_META[r.tier] || {}).cls || ""}">${esc((PERP_TIER_META[r.tier] || {}).label || r.tier)}</span> <b>${r.score}</b>`],
    ["Price · 24h · 7d", (r) => `${fmtPx(r.crash_metrics?.price)} · <span class="${cls(r.crash_metrics?.ret_24h)}">${fmtPct(r.crash_metrics?.ret_24h, 1, true)}</span> · <span class="${cls(r.crash_metrics?.ret_7d)}">${fmtPct(r.crash_metrics?.ret_7d, 1, true)}</span>`],
    ["Peak DD · 4h RSI", (r) => `<span class="down">${fmtPct(r.crash_metrics?.dd_from_peak, 1)}</span> · RSI ${fmtNum(r.crash_metrics?.rsi_4h, 1)}`],
    ["Funding 8h · OI", (r) => `${fmtPct(r.pos?.kraken_funding_8h_pct, 4, true)} · ${fmtBigUsd(r.pos?.oi_usd_total || r.pos?.oi_usd_kraken)}`],
    ["Margin · Lev", (r) => r.recommended_plan ? `${fmtEur(r.recommended_plan.margin_eur)} @ <b>${r.recommended_plan.leverage}×</b>` : "–"],
    ["Target / Stop", (r) => r.recommended_plan ? `<span class="up">${fmtSignedEur(r.recommended_plan.profit_at_target_eur)}</span> / <span class="down">−${fmtEur(r.recommended_plan.max_loss_eur)}</span>` : "–"],
    ["Expected EV", (r) => r.recommended_plan ? `<b class="${cls(r.recommended_plan.ev_eur)}">${fmtSignedEur(r.recommended_plan.ev_eur)}</b> (${r.recommended_plan.expected_r >= 0 ? "+" : ""}${r.recommended_plan.expected_r}R)` : "–"],
    ["Win % · R:R · Liq", (r) => r.recommended_plan ? `${(r.recommended_plan.p_win * 100).toFixed(0)}% · ${r.recommended_plan.rr}:1 · ${fmtPx(r.recommended_plan.liquidation)}` : "–"],
  ];

  el.innerHTML = `<div class="pp-card-head" style="margin-bottom:6px">
      <b style="font-size:13px">Side-by-Side Comparison (${cols.length}/3)</b>
      <button type="button" class="mini-btn" id="pcmpClear">Clear</button>
    </div>
    <div class="table-wrap"><table class="kv cmp-tbl">
      <tr><th>Metric</th>${cols.map((r) => `<th class="num"><b>${esc(r.display)}</b> <small class="muted">${esc(r.symbol)}</small> <button type="button" class="cmp-x" data-prm="${esc(r.symbol)}" title="Remove">×</button></th>`).join("")}</tr>
      ${metricRows.map(([lbl, fn]) => `<tr><td class="muted">${lbl}</td>${cols.map((r) => `<td class="num">${fn(r)}</td>`).join("")}</tr>`).join("")}
    </table></div>`;
  $("#pcmpClear").addEventListener("click", () => {
    ctx.cstate.perps.compare = [];
    renderPerpCompareTray(ctx);
    renderPerpWorkbench(ctx);
    renderPerpTable(ctx);
  });
  $$(".cmp-x", el).forEach((b) =>
    b.addEventListener("click", () => {
      ctx.cstate.perps.compare = ctx.cstate.perps.compare.filter((x) => x.symbol !== b.dataset.prm);
      renderPerpCompareTray(ctx);
      renderPerpWorkbench(ctx);
      renderPerpTable(ctx);
    })
  );
}

// ---------- 5. 8-Column Visual Kraken Perpetuals Board ----------
export function mountPerpBoard(ctx) {
  const board = $("#crashBoard");
  if (!board) return;
  const ps = ctx.cstate.perps;
  board.innerHTML = `
    <div class="pp-filters" id="perpFilters">
      <div class="chips" data-pfilter="tier">
        <button data-v="recommended" class="${ps.filters.tier === "recommended" ? "on" : ""}">Recommended</button>
        <button data-v="long" class="${ps.filters.tier === "long" ? "on" : ""}">Longs</button>
        <button data-v="short" class="${ps.filters.tier === "short" ? "on" : ""}">Shorts</button>
        <button data-v="watch" class="${ps.filters.tier === "watch" ? "on" : ""}">Watch</button>
        <button data-v="no_edge" class="${ps.filters.tier === "no_edge" ? "on" : ""}">No Edge</button>
        <button data-v="holdings" class="${ps.filters.tier === "holdings" ? "on" : ""}">My Positions</button>
        <button data-v="all" class="${ps.filters.tier === "all" ? "on" : ""}">All</button>
      </div>
      <div class="chips" data-pfilter="cls">
        <button data-v="any" class="${ps.filters.cls === "any" ? "on" : ""}">All Classes</button>
        <button data-v="stocks" class="${ps.filters.cls === "stocks" ? "on" : ""}">Stocks</button>
        <button data-v="crypto" class="${ps.filters.cls === "crypto" ? "on" : ""}">Crypto</button>
        <button data-v="commodities" class="${ps.filters.cls === "commodities" ? "on" : ""}">Commodities</button>
        <button data-v="fx_pre" class="${ps.filters.cls === "fx_pre" ? "on" : ""}">FX &amp; Pre-IPO</button>
      </div>
      <span class="sector-pill" id="perpGroupPill" hidden></span>
      <input type="search" id="perpTableSearch" placeholder="Search ~196 perps…" value="${esc(ps.filters.q)}" autocomplete="off" />
      <div class="count" id="crashCount"></div>
    </div>
    <div class="table-wrap">
      <table class="grid perp-grid" id="perpGrid">
        <thead>
          <tr>
            <th data-psort="rank">Contract</th>
            <th data-psort="side">Call</th>
            <th>4H Trend</th>
            <th data-psort="score" class="num">Score ${helpBtn("perp_score")}</th>
            <th data-psort="funding" class="num">Funding ${helpBtn("perp_funding")}</th>
            <th data-psort="pwin" class="num">Odds ${helpBtn("perp_odds")}</th>
            <th data-psort="ev" class="num">Plan &amp; EV ${helpBtn("perp_ev")}</th>
            <th class="num">Actions</th>
          </tr>
        </thead>
        <tbody id="crashRows"></tbody>
      </table>
      <div class="empty" id="crashEmpty" hidden></div>
    </div>
  `;
  bindPerpBoardEvents(ctx);
}

function sortPerpVal(r, key) {
  const p = r.recommended_plan || {};
  switch (key) {
    case "rank": return r.rank;
    case "display": return r.display;
    case "side": return { strong_trade: 0, tactical_trade: 1, watch: 2, no_edge: 3 }[r.tier] ?? 9;
    case "score": return r.score;
    case "funding": return r.pos?.kraken_funding_8h_pct;
    case "pwin": return p.p_win;
    case "ev": return p.ev_eur;
  }
  return 0;
}

function filteredPerpRows(ctx) {
  const ps = ctx.cstate.perps;
  const { tier, cls: clsFilter, group, q } = ps.filters;
  const qq = q.trim().toLowerCase();
  const rows = ps.rows.filter((r) => {
    if (qq) {
      const hay = `${r.symbol} ${r.display} ${r.name} ${r.archetype} ${r.group} ${r.inst?.category || ""}`.toLowerCase();
      if (!hay.includes(qq)) return false;
    }
    if (tier === "holdings" && !derivHeldFor(ctx, r.symbol)) return false;
    else if (tier === "recommended" && !["strong_trade", "tactical_trade"].includes(r.tier)) return false;
    else if (tier === "long" && !(r.recommended_side === "long" || (r.tier === "watch" && r.best_side === "long"))) return false;
    else if (tier === "short" && !(r.recommended_side === "short" || (r.tier === "watch" && r.best_side === "short"))) return false;
    else if (["watch", "no_edge"].includes(tier) && r.tier !== tier) return false;

    const eac = r.effective_asset_class;
    if (clsFilter === "stocks" && !["stock", "index"].includes(eac)) return false;
    if (clsFilter === "crypto" && eac !== "crypto") return false;
    if (clsFilter === "commodities" && eac !== "commodity") return false;
    if (clsFilter === "fx_pre" && !["forex", "pre_ipo", "fiat_stablecoin"].includes(eac)) return false;

    if (group && r.group !== group) return false;
    return true;
  });

  const { key, asc } = ps.sort;
  rows.sort((a, b) => {
    const va = sortPerpVal(a, key);
    const vb = sortPerpVal(b, key);
    const d = typeof va === "string" ? String(va).localeCompare(String(vb)) : (va ?? -1e9) - (vb ?? -1e9);
    return asc ? d : -d;
  });
  return rows;
}

function perpRowHtml(ctx, r) {
  const ps = ctx.cstate.perps;
  const cm = r.crash_metrics || {};
  const pos = r.pos || {};
  const p = r.recommended_plan || {};
  const tm = PERP_TIER_META[r.tier] || { label: r.tier, cls: "ne" };
  const dim = r.tier === "no_edge";
  const flagged = (r.flags || []).length ? `<span class="flag-dot" title="${esc(r.flags.join("\n"))}"></span>` : "";
  const isOpen = ps.open.has(r.symbol);
  const inCmp = ps.compare.some((x) => x.symbol === r.symbol);

  const sideHtml =
    r.recommended_side !== "none"
      ? `${sideBadgeHtml(r.recommended_side)} <span class="tier-pill ${tm.cls}">${esc(tm.label)}</span>`
      : `<span class="side none">${r.best_side && r.best_side !== "none" ? `(${esc(r.best_side)})` : "NONE"}</span> <span class="tier-pill ${tm.cls}">${esc(tm.label)}</span>`;

  const held = derivHeldFor(ctx, r.symbol);
  const heldTag = held
    ? `<span class="held-tag ${held.side}">OPEN ${held.side.toUpperCase()} ${fmtSignedEur(held.unrealized_pnl_eur)}</span>` +
      (r.recommended_side !== "none" && r.recommended_side !== held.side ? `<span class="conflict-tag">${icon("warn")} OPPOSES</span>` : "")
    : "";

  const pWinPct = p.p_win != null ? Math.round(p.p_win * 100) : null;
  const pLossPct = p.p_loss != null ? Math.round(p.p_loss * 100) : pWinPct != null ? Math.max(0, 100 - pWinPct - 35) : null;
  const pToPct = p.p_timeout != null ? Math.round(p.p_timeout * 100) : pWinPct != null ? Math.max(0, 100 - pWinPct - (pLossPct || 0)) : null;

  const oddsHtml =
    pWinPct != null
      ? `<div class="pp-odds-bar"><i style="width:${pWinPct}%;background:var(--up)"></i><i style="width:${pToPct}%;background:var(--panel-3)"></i><i style="width:${pLossPct}%;background:var(--down)"></i></div>
         <span><b>${pWinPct}%</b> · ${p.rr}:1</span>`
      : `<span class="muted">–</span>`;

  const fundVal = pos.kraken_funding_8h_pct;
  const fundCls = fundVal == null ? "" : fundVal < 0 ? "up" : "down";

  return `<tr class="row pp-row ${dim ? "dim" : ""} ${isOpen ? "open" : ""}" data-psym="${esc(r.symbol)}" tabindex="0" aria-expanded="${isOpen}">
    <td>
      <div>
        <span class="muted" style="margin-right:5px">#${r.rank ?? ""}</span>
        <b>${esc(r.display)}</b>
        ${!r.inst?.region_ok ? `<span class="restricted">region</span>` : ""}${heldTag}${flagged}
        <span class="pp-sub">${esc(r.name)}</span>
      </div>
    </td>
    <td><div style="display:flex;align-items:center;gap:5px">${sideHtml}</div></td>
    <td>${renderPerpSparkline(r)}</td>
    <td class="num">
      <div style="display:inline-flex;align-items:center;gap:7px">
        ${renderConvictionRing(r.score, r.tier, 28)}
        <div style="text-align:right">
          <b class="${cls(cm.ret_7d)}">${fmtPct(cm.ret_7d, 1, true)}</b>
          <span class="pp-sub down">${fmtPct(cm.dd_from_peak, 1)} DD</span>
        </div>
      </div>
    </td>
    <td class="num">
      <b class="${fundCls}">${fmtPct(fundVal, 3, true)}/8h</b>
      <span class="pp-sub ${cls(cm.ret_24h)}">${fmtPct(cm.ret_24h, 1, true)} 24h</span>
    </td>
    <td class="num">${oddsHtml}</td>
    <td class="num">
      <b class="${cls(p.ev_eur)}">${p.ev_eur != null ? fmtSignedEur(p.ev_eur) : "–"}</b>
      <span class="pp-sub">${p.margin_eur != null ? `${fmtEur(p.margin_eur, 0)} @ ${p.leverage}×` : "No edge"}</span>
    </td>
    <td class="num row-acts">
      <button type="button" class="mini-btn" data-pmodal="${esc(r.symbol)}" data-pmode="open_perp">Trade</button>
      <button type="button" class="mini-btn" data-pact="research" data-sym="${esc(r.symbol)}">Analyze</button>
      <button type="button" class="mini-btn ${inCmp ? "act-primary" : ""}" data-pact="cmp" data-sym="${esc(r.symbol)}">${inCmp ? "Cmp" : "+Cmp"}</button>
      <button type="button" class="pp-chev-btn" aria-label="Expand row details">${icon("chevron")}</button>
    </td>
  </tr>
  <tr class="detail" data-pfor="${esc(r.symbol)}"><td colspan="8"><div class="expander ${isOpen ? "open" : ""}"><div>${isOpen ? perpDetailHtml(ctx, r) : ""}</div></div></td></tr>`;
}

function perpDetailHtml(ctx, r) {
  const side = ctx.cstate.perps.sideView[r.symbol] || (r.recommended_side && r.recommended_side !== "none" ? r.recommended_side : r.best_side);
  return `<div class="pp-detail-inner">
    <div>
      ${renderPillarsAndLsHtml(ctx, r, side)}
      <div style="display:flex;gap:8px;margin-top:8px;flex-wrap:wrap">
        <button type="button" class="ghost" data-pact="research" data-sym="${esc(r.symbol)}">Open full dossier in Workbench →</button>
        <button type="button" class="ghost" data-pact="cmp" data-sym="${esc(r.symbol)}">+ Compare</button>
      </div>
    </div>
    <div>
      <div class="pp-chart-card">
        <div class="pp-chart-top">
          <span><b>${esc(r.display)}</b> 4H · Profit &amp; Risk zones · <span style="color:#6ea8fe">SMA20</span>/<span style="color:#f0b429">50</span>/<span style="color:#c084fc">200</span></span>
          <span class="pp-hud" id="prowHud_${esc(r.symbol)}">Hover candles for OHLC</span>
        </div>
        <svg class="pp-candle-svg" id="prowChart_${esc(r.symbol)}"></svg>
      </div>
      <div class="row-ticket-slot" data-rticket="${esc(r.symbol)}">${renderPerpTicketHtml(r, side)}</div>
    </div>
  </div>`;
}

export function renderPerpTable(ctx) {
  const ps = ctx.cstate.perps;
  const rows = filteredPerpRows(ctx);
  const tbody = $("#crashRows");
  if (!tbody) return;
  tbody.innerHTML = rows.map((r) => perpRowHtml(ctx, r)).join("");
  $("#crashCount").textContent = ps.rows.length ? `${rows.length} of ${ps.rows.length}` : "";

  const pill = $("#perpGroupPill");
  if (pill) {
    if (ps.filters.group) {
      pill.hidden = false;
      pill.innerHTML = `Cohort: <b>${esc(ps.filters.group)}</b> <button type="button" id="clearPGrpBtn">×</button>`;
      $("#clearPGrpBtn").addEventListener("click", () => {
        ps.filters.group = null;
        renderPerpMacroSection(ctx);
        renderPerpTable(ctx);
      });
    } else {
      pill.hidden = true;
    }
  }

  const empty = $("#crashEmpty");
  if (!ps.rows.length) {
    empty.hidden = false;
    empty.innerHTML = `<h2>No Kraken perpetuals scan yet</h2><p>Click <b>Scan all perpetuals</b> above to run the full 8-stage suite across every Kraken perpetual (~196 contracts), or search any symbol in <b>Inspect Contract</b> above right now.</p>`;
  } else if (!rows.length) {
    empty.hidden = false;
    empty.innerHTML = `<h2>No perpetual contracts match current filters</h2><p>Switch to <b>All</b> or clear the cohort/search filter to inspect all scanned Kraken perpetuals.</p>`;
  } else {
    empty.hidden = true;
  }

  $$("#perpGrid th[data-psort]").forEach((th) => {
    th.classList.toggle("sorted", th.dataset.psort === ps.sort.key);
    th.classList.toggle("asc", th.dataset.psort === ps.sort.key && ps.sort.asc);
  });

  rows.forEach((r) => {
    if (ps.open.has(r.symbol)) {
      drawPerpChart(`prowChart_${r.symbol}`, r, "4h", ps.sideView[r.symbol]);
    }
  });
}

function togglePerpRow(ctx, sym) {
  const ps = ctx.cstate.perps;
  const r = ps.rows.find((x) => x.symbol === sym);
  if (!r) return;
  const tr = document.querySelector(`#crashRows tr.row[data-psym="${sym}"]`);
  const exp = document.querySelector(`#crashRows tr.detail[data-pfor="${sym}"] .expander`);
  if (!tr || !exp) return;
  if (ps.open.has(sym)) {
    ps.open.delete(sym);
    tr.classList.remove("open");
    tr.setAttribute("aria-expanded", "false");
    exp.classList.remove("open");
  } else {
    ps.open.add(sym);
    tr.classList.add("open");
    tr.setAttribute("aria-expanded", "true");
    exp.firstElementChild.innerHTML = perpDetailHtml(ctx, r);
    drawPerpChart(`prowChart_${r.symbol}`, r, "4h", ps.sideView[r.symbol]);
    requestAnimationFrame(() => exp.classList.add("open"));
  }
}

function bindPerpBoardEvents(ctx) {
  const board = $("#crashBoard");
  if (!board) return;
  const ps = ctx.cstate.perps;
  $$(".chips[data-pfilter]", board).forEach((g) =>
    g.addEventListener("click", (e) => {
      const b = e.target.closest("button");
      if (!b) return;
      ps.filters[g.dataset.pfilter] = b.dataset.v;
      $$("button", g).forEach((x) => x.classList.toggle("on", x === b));
      renderPerpTable(ctx);
    })
  );
  $("#perpTableSearch").addEventListener("input", (e) => {
    ps.filters.q = e.target.value;
    renderPerpTable(ctx);
  });
  $$("#perpGrid th[data-psort]").forEach((th) =>
    th.addEventListener("click", (e) => {
      if (e.target.closest(".help-btn")) return;
      const k = th.dataset.psort;
      ps.sort = {
        key: k,
        asc: ps.sort.key === k ? !ps.sort.asc : ["rank", "display", "side"].includes(k),
      };
      renderPerpTable(ctx);
    })
  );
  $("#crashRows").addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const tr = e.target.closest("tr.row");
    if (tr && !e.target.closest("button, a")) {
      e.preventDefault();
      togglePerpRow(ctx, tr.dataset.psym);
    }
  });
  $("#crashRows").addEventListener("click", (e) => {
    const qBtn = e.target.closest("[data-pq-open]");
    if (qBtn) {
      e.stopPropagation();
      quickOpenPerpBySymbol(ctx, qBtn.dataset.pqOpen, qBtn.dataset.pqSide);
      return;
    }
    const mBtn = e.target.closest("[data-pmodal]");
    if (mBtn) {
      e.stopPropagation();
      openPerpModalBySymbol(ctx, mBtn.dataset.pmodal, mBtn.dataset.pmode || "open_perp", mBtn.dataset.pside);
      return;
    }
    const sideBtn = e.target.closest("[data-toggle-side]");
    if (sideBtn) {
      e.stopPropagation();
      const sym = sideBtn.dataset.toggleSide;
      const r = ps.rows.find((x) => x.symbol === sym);
      if (r) {
        ps.sideView[sym] = sideBtn.dataset.nextSide;
        const exp = document.querySelector(`#crashRows tr.detail[data-pfor="${sym}"] .expander`);
        if (exp) exp.firstElementChild.innerHTML = perpDetailHtml(ctx, r);
        drawPerpChart(`prowChart_${sym}`, r, "4h", ps.sideView[sym]);
      }
      return;
    }
    const actBtn = e.target.closest("[data-pact]");
    if (actBtn) {
      e.stopPropagation();
      const sym = actBtn.dataset.sym;
      if (actBtn.dataset.pact === "research") {
        $("#pwbInput").value = sym;
        ctx.runPerpResearch(sym);
        $("#crashWorkbench")?.scrollIntoView({ behavior: "smooth", block: "start" });
      } else if (actBtn.dataset.pact === "cmp") {
        const rec = ps.rows.find((x) => x.symbol === sym);
        if (rec) {
          togglePerpCompare(ctx, rec);
          renderPerpTable(ctx);
        }
      }
      return;
    }
    const tr = e.target.closest("tr.row");
    if (tr && !e.target.closest("a, .help-btn")) togglePerpRow(ctx, tr.dataset.psym);
  });
}

export function renderPerpFoot(ctx) {
  const el = $("#crashFoot");
  const sm = ctx.cstate.perps.scan?.summary;
  if (!el || !sm) {
    if (el) el.innerHTML = "";
    return;
  }
  const cov = sm.coverage || {};
  el.innerHTML = `
    <div>Coverage: <b>${cov.scanned}</b> Kraken perpetual contracts analyzed (${cov.region_ok} eligible in ${esc((sm.region || "eu").toUpperCase())}, ${cov.with_cross_derivs} with cross-exchange Binance/Bybit/Hyperliquid data, ${cov.with_equity_financials} with 4Y corporate financials).</div>
    <div>Probabilities &amp; sizing anchor on Remora's 1-year Kraken replay calibration + shrunk 4h crash setup backtests, with isolated-margin liquidation ≥1.6–2.1× stop clearance. Estimates only, not financial advice; Remora never executes orders automatically.</div>
  `;
}

// ---------- 6. SVG Candlestick Chart with Profit/Risk Zones, Volume, Levels & Hover HUD ----------
export function drawPerpChart(svgId, rec, tf = "4h", sideOverride = null) {
  const svg = document.getElementById(svgId);
  if (!svg) return;
  const full = tf === "1d" ? (rec.chart_1d || []) : (rec.chart_4h || rec.chart_1d || []);
  const W = Math.max(320, Math.round(svg.clientWidth || 580));
  const H = Math.round(svg.clientHeight || 220);
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  if (!full.length) {
    svg.innerHTML = `<text x="${W / 2}" y="${H / 2}" fill="currentColor" text-anchor="middle" opacity=".5" font-size="12">No candle history</text>`;
    return;
  }
  const data = full.slice(-110);
  const side = sideOverride || (rec.recommended_side && rec.recommended_side !== "none" ? rec.recommended_side : rec.best_side);
  const p = (rec.plans || {})[side] || rec.recommended_plan || {};
  const padR = 96;
  const padT = 10;
  const padB = 22;
  const plotW = W - padR;
  const plotH = H - padT - padB;

  const held = _perpPortfolioLookup[String(rec.symbol || "").toUpperCase()];
  let lo = Math.min(...data.map((d) => d[3]));
  let hi = Math.max(...data.map((d) => d[2]));
  for (const v of [p.target, p.stop, p.liquidation, p.entry, held?.entry_price]) {
    if (v && v > 0) {
      lo = Math.min(lo, v);
      hi = Math.max(hi, v);
    }
  }
  const span = hi - lo || hi * 0.02;
  lo -= span * 0.05;
  hi += span * 0.05;
  const y = (v) => padT + (1 - (v - lo) / (hi - lo)) * plotH;
  const n = data.length;
  const cw = plotW / n;

  const css = getComputedStyle(document.documentElement);
  const gv = (k) => css.getPropertyValue(k).trim();
  const up = gv("--up");
  const down = gv("--down");
  const faint = gv("--faint");
  const mute = gv("--mute");
  const grid = gv("--line-soft");
  const ink = gv("--bg");

  let g = "";

  // Shaded profit & risk zones
  if (p.entry > 0 && p.target > 0) {
    const yTop = Math.max(padT, Math.min(y(p.entry), y(p.target)));
    const yBot = Math.min(H - padB, Math.max(y(p.entry), y(p.target)));
    if (yBot > yTop) {
      g += `<rect x="0" y="${yTop.toFixed(1)}" width="${plotW}" height="${(yBot - yTop).toFixed(1)}" fill="rgba(74, 222, 128, 0.075)"/>`;
    }
  }
  if (p.entry > 0 && p.stop > 0) {
    const yTop = Math.max(padT, Math.min(y(p.entry), y(p.stop)));
    const yBot = Math.min(H - padB, Math.max(y(p.entry), y(p.stop)));
    if (yBot > yTop) {
      g += `<rect x="0" y="${yTop.toFixed(1)}" width="${plotW}" height="${(yBot - yTop).toFixed(1)}" fill="rgba(248, 113, 113, 0.075)"/>`;
    }
  }

  const step = niceStep((hi - lo) / 5);
  for (let t = Math.ceil(lo / step) * step; t <= hi; t += step) {
    g += `<line x1="0" x2="${plotW}" y1="${y(t)}" y2="${y(t)}" stroke="${grid}" stroke-width="1"/><text x="${plotW + 8}" y="${y(t) + 4}" fill="${faint}" font-family="var(--f-mono)" font-size="10.5">${fmtPx(t)}</text>`;
  }

  const every = Math.max(1, Math.round(n / 6));
  for (let i = every; i < n; i += every) {
    const d = new Date(data[i][0] * 1000);
    const label = d.toLocaleDateString([], { month: "short", day: "numeric" });
    g += `<text x="${i * cw + cw / 2}" y="${H - 6}" fill="${faint}" font-family="var(--f-mono)" font-size="10" text-anchor="middle">${label}</text>`;
  }

  // Subtle bottom volume bars
  const maxVol = Math.max(...data.map((d) => Number(d[5]) || 0));
  if (maxVol > 0) {
    const volH = plotH * 0.14;
    data.forEach((d, i) => {
      const vol = Number(d[5]) || 0;
      if (vol <= 0) return;
      const vh = Math.max(1, (vol / maxVol) * volH);
      const col = d[4] >= d[1] ? up : down;
      g += `<rect x="${(i * cw + cw * 0.18).toFixed(1)}" y="${(H - padB - vh).toFixed(1)}" width="${Math.max(1, cw * 0.64).toFixed(1)}" height="${vh.toFixed(1)}" fill="${col}" opacity="0.18"/>`;
    });
  }

  // Candlesticks
  data.forEach((d, i) => {
    const [, o, h, l, c] = d;
    const x = i * cw + cw / 2;
    const col = c >= o ? up : down;
    g += `<line x1="${x}" x2="${x}" y1="${y(h)}" y2="${y(l)}" stroke="${col}" stroke-width="1"/>`;
    const top = y(Math.max(o, c));
    const bh = Math.max(1, Math.abs(y(o) - y(c)));
    g += `<rect x="${x - cw * 0.34}" y="${top}" width="${Math.max(1, cw * 0.68)}" height="${bh}" fill="${col}"/>`;
  });

  // Moving averages (SMA20/50/200 at indices 7, 8, 9)
  for (const [idx, col] of [[7, "#6ea8fe"], [8, "#f0b429"], [9, "#c084fc"]]) {
    const pts = [];
    data.forEach((d, i) => {
      if (d[idx] != null && d[idx] >= lo && d[idx] <= hi) {
        pts.push(`${(i * cw + cw / 2).toFixed(1)},${y(d[idx]).toFixed(1)}`);
      }
    });
    if (pts.length > 2) g += `<polyline fill="none" stroke="${col}" stroke-width="1.2" opacity="0.85" points="${pts.join(" ")}"/>`;
  }

  // Price level lines & non-overlapping right-axis tags
  const lvls = [
    [p.target, up, "Tgt", "4 3", ink],
    [held?.entry_price, "#f59e0b", "MyEnt", "2 3", ink],
    [p.entry, "#6ea8fe", "Ent", "2 3", ink],
    [p.stop, down, "Stp", "4 3", ink],
    [p.liquidation, "#f59e0b", "Liq", "2 2", ink],
  ].filter((l) => l[0]);

  const tags = lvls.map((l) => ({ l, ty: Math.max(padT + 8, Math.min(H - padB - 8, y(l[0]))) })).sort((a, b) => a.ty - b.ty);
  for (let i = 1; i < tags.length; i++) {
    if (tags[i].ty - tags[i - 1].ty < 17) tags[i].ty = Math.min(H - padB - 8, tags[i - 1].ty + 17);
  }
  for (const { l: [val, col, lbl, dash, txt], ty } of tags) {
    g += `<line x1="0" x2="${plotW}" y1="${y(val)}" y2="${y(val)}" stroke="${col}" stroke-width="1" stroke-dasharray="${dash}" opacity="0.9"/>`;
    g += `<rect x="${plotW + 2}" y="${ty - 8}" width="${padR - 4}" height="16" rx="0" fill="${col}"/><text x="${plotW + 6}" y="${ty + 3.5}" fill="${txt}" font-family="var(--f-mono)" font-size="10" font-weight="600">${lbl} ${fmtPx(val).replace("$", "")}</text>`;
  }

  // Transparent hover columns for OHLC HUD readout
  data.forEach((_, i) => {
    g += `<rect class="pp-candle-hit" data-cidx="${i}" x="${(i * cw).toFixed(1)}" y="${padT}" width="${cw.toFixed(1)}" height="${plotH}" fill="transparent"/>`;
  });

  svg.innerHTML = g;

  const hudId = svgId.startsWith("pwbChart_")
    ? svgId.replace("pwbChart_", "pwbHud_")
    : svgId.startsWith("prowChart_")
      ? svgId.replace("prowChart_", "prowHud_")
      : null;
  const hud = hudId ? document.getElementById(hudId) : null;
  if (hud) {
    $$(".pp-candle-hit", svg).forEach((hit) => {
      hit.addEventListener("mouseenter", () => {
        const bar = data[Number(hit.dataset.cidx)];
        if (!bar) return;
        const [ts, o, h, l, c] = bar;
        const dt = new Date(ts * 1000).toLocaleDateString([], { month: "short", day: "numeric" });
        hud.innerHTML = `${esc(dt)} · O <b>${fmtPx(o)}</b> H <b>${fmtPx(h)}</b> L <b>${fmtPx(l)}</b> C <b class="${c >= o ? "up" : "down"}">${fmtPx(c)}</b>`;
      });
    });
    svg.onmouseleave = () => {
      hud.textContent = "Hover candles for OHLC";
    };
  }
}

export function renderAllPerps(ctx) {
  renderPerpMacroSection(ctx);
  renderPerpPortfolio(ctx);
  renderPerpWorkbench(ctx);
  renderPerpCompareTray(ctx);
  renderPerpTable(ctx);
  renderPerpFoot(ctx);
}
