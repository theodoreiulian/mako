// Remora UI: Portfolio Manager (default), Sunday trades, and the Perpetuals scan. Vanilla ES module, no build step.
import { icon } from "/static/icons.js";
import { helpBtn, initHelpSystem, registerHelpTerms } from "/static/help.js";
import {
  initCrash,
  onCrashSettingsUpdated,
  onCrashViewShown,
  openCrashResearch,
  setCrashHandlers,
  setPortfolioData,
  triggerCrashScanFromExternal,
} from "/static/crash.js";
import {
  applyLivePortfolioData,
  getPortfolioState,
  initPortfolio,
  jumpToPortfolioPosition,
  onCrashScanCompleted,
  onPortfolioSettingsUpdated,
  onPortfolioViewShown,
  renderKrakenKeysControls,
} from "/static/portfolio.js";
import { openTradeModal, quickExecute } from "/static/trade_modal.js";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const state = {
  settings: null,
  weekend: null,
  wkTimer: null,
  activeView: "portfolio",
  wkTableFilter: "all",
  wkShowAllDrift: false,
  wkFlashSym: null,
};

registerHelpTerms({
  wk_strategy: {
    title: "Sunday Reversal Strategy",
    body: "Stock & index perpetuals trade 24/7 while Wall Street is closed. Thin weekend flow often pushes prices >1% away from Friday's close; when US futures and NYSE reopen, they tend to snap back.",
    tip: "Rule: Fade moves >1% on Sunday, set a wide 3× safety stop, and close 1 hour after Monday's market open.",
  },
  wk_timeline: {
    title: "Weekend Timing Window",
    body: "Entry opens Sunday afternoon, but backtests found the Sweet Spot (last ~2 hours before Cutoff) performs best. Never open new trades after Cutoff because US futures start repricing.",
    tip: "All positions close 1h after Monday's Wall Street open regardless of P&L.",
  },
  wk_book: {
    title: "Book Risk & Reward",
    body: "Compares total upside if every trade snaps back to Friday's close, realistic Expected Value (EV), and worst-case loss if all stops trigger simultaneously.",
    tip: "Remora caps combined stop-losses at 30% of your capital.",
  },
  wk_evidence: {
    title: "1-Year Backtest Evidence",
    body: "Historical replay after 0.45% trading fees: tracks win rate, average net return per trade, and worst single trade across market regimes.",
    tip: "Aug–Nov drove most gains while earlier months averaged near break-even — start with small sizes.",
  },
  wk_drift: {
    title: "Weekend Drift Scanner (±1% Rule)",
    body: "Measures how far each stock or index perpetual moved since Friday's 16:00 ET close. Moves inside the shaded ±1% center band are ignored as noise.",
    tip: "Moved UP (>+1%) = SHORT to fade back down. Moved DOWN (<−1%) = LONG to fade back up.",
  },
  wk_snapback: {
    title: "Snapback Price Map",
    body: "Shows the gap between Friday's Close and Today's price (green snapback direction), alongside your 3× safety Stop-Loss (red risk zone).",
    tip: "No Take-Profit order is placed — profits can run past Friday's close until Monday's timed exit.",
  },
  wk_margin: {
    title: "Margin & Position Size",
    body: "Margin is your cash locked per trade. Position size equals Margin × Leverage.",
    tip: "Sized automatically so even hitting the 3× stop respects your risk limit.",
  },
  wk_reverts: {
    title: "If It Reverts",
    body: "Estimated euro profit (after trading fees) if price returns strictly to Friday's closing level.",
  },
  wk_ev: {
    title: "Expected Value (EV)",
    body: "Conservative average euro return per trade based on historical win rate and costs.",
  },
  wk_stop_loss: {
    title: "Loss @ 3× Stop",
    body: "Wide disaster Stop-Loss placed at 3× the weekend move so normal Sunday volatility does not shake you out early.",
    tip: "Shows the exact euro loss if that stop triggers.",
  },
});

// ---------- formatting ----------
function fmtPx(x) {
  if (x == null || isNaN(x)) return "–";
  const a = Math.abs(x);
  const d = a >= 1000 ? 1 : a >= 100 ? 2 : a >= 1 ? 3 : a >= 0.01 ? 5 : 8;
  return Number(x).toLocaleString("en-US", { minimumFractionDigits: Math.min(d, 2), maximumFractionDigits: d });
}
const fmtPct = (x, d = 1, sign = false) => (x == null || isNaN(x) ? "–" : `${sign && x > 0 ? "+" : ""}${Number(x).toFixed(d)}%`);
const fmtEur = (x, d = 2) => (x == null || isNaN(x) ? "–" : `${x < 0 ? "−" : ""}${Math.abs(x).toFixed(d)} €`);
const cls = (x) => (x > 0 ? "up" : x < 0 ? "down" : "");
const fmtSignedEur = (x) => (x == null || isNaN(x) ? "–" : `${x > 0 ? "+" : x < 0 ? "−" : ""}${Math.abs(x).toFixed(2)} €`);

// ---------- API ----------
async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
}

// ---------- view switching ----------
const VIEW_TITLES = {
  portfolio: "Remora · Portfolio manager",
  weekend: "Remora · Sunday trades",
  crash: "Remora · Perpetuals",
};

function switchView(v) {
  state.activeView = v;
  $$(".view").forEach((b) => {
    const on = b.dataset.view === v;
    b.classList.toggle("on", on);
    b.setAttribute("aria-selected", String(on));
  });
  $("#portfolioView").hidden = v !== "portfolio";
  $("#weekendView").hidden = v !== "weekend";
  $("#crashView").hidden = v !== "crash";
  document.title = VIEW_TITLES[v] || "Remora";
  if (v === "portfolio") onPortfolioViewShown();
  else if (v === "weekend") renderWeekend();
  else if (v === "crash") onCrashViewShown();
}

function updateHeaderPortfolioPill(pf) {
  const pill = $("#headerPfPill");
  if (!pill) return;
  if (!pf || !pf.connected) {
    pill.hidden = true;
    return;
  }
  const c = pf.combined || {};
  const pnl = c.total_unrealized_pnl_eur;
  const hStatus = c.overall_health_status || "healthy";
  pill.hidden = false;
  pill.innerHTML = `<span class="pf-dot ${esc(hStatus)}"></span><span>Kraken <b>${fmtEur(c.total_value_eur, 0)}</b></span><span class="${cls(pnl)}">${fmtSignedEur(pnl)}</span><span class="muted">${c.overall_health_score ?? "–"}/100</span>`;
}

// ---------- settings ----------
const SETTINGS_FORM = [
  ["Money", [
    ["capital_eur", "Capital (€)", "number"], ["margin_min_eur", "Min margin per trade (€)", "number"], ["margin_max_eur", "Max margin per trade (€)", "number"],
    ["leverage_min", "Min leverage", "number"], ["leverage_max", "Max leverage", "number"],
    ["max_positions", "Max open positions", "number", "Used by the Perpetuals book"],
    ["risk_profile", "Risk profile", ["conservative", "balanced", "growth"], "growth = ¼ Kelly, ≤3% of capital lost per stop"],
    ["max_portfolio_margin_pct", "Max share of capital as margin", "number"],
  ]],
  ["Trading Execution", [
    ["trading_dry_run", "Dry-Run / Paper mode", "checkbox", "Simulate order placements locally without sending live Kraken orders"],
  ]],
  ["Kraken", [
    ["region", "Platform", ["eu", "intl"], "eu = Kraken EU (MiFID) contracts and 10x retail cap"],
    ["taker_fee", "Taker fee", "number"],
  ]],
];

function ensureDrawerKrakenSlot() {
  let slot = $("#drawerKrakenSlot");
  if (!slot) {
    slot = document.createElement("div");
    slot.id = "drawerKrakenSlot";
    slot.className = "drawer-kraken";
    $("#drawer").appendChild(slot);
  }
  return slot;
}

function renderSettings() {
  const s = state.settings || {};
  $("#settingsForm").innerHTML = SETTINGS_FORM.map(([legend, fields]) => `<fieldset><legend>${legend}</legend>${fields.map(([key, label, type, hint]) => {
    let input;
    if (Array.isArray(type)) {
      input = `<select name="${key}">${type.map((o) => `<option ${s[key] === o ? "selected" : ""}>${o}</option>`).join("")}</select>`;
    } else if (type === "checkbox") {
      input = `<input type="checkbox" name="${key}" ${s[key] ? "checked" : ""}/>`;
    } else {
      input = `<input type="${type}" name="${key}" value="${esc(s[key])}" step="any"/>`;
    }
    return `<label><span>${label}${hint ? `<small>${esc(hint)}</small>` : ""}</span>${input}</label>`;
  }).join("")}</fieldset>`).join("") + `<button class="save" type="submit">Save settings</button>`;

  const slot = ensureDrawerKrakenSlot();
  slot.innerHTML = `<div class="drawer-k-head"><h3>Kraken Futures API</h3><button type="button" class="mini-btn" id="drawerSyncCapBtn">Sync Capital from Kraken</button></div><div id="drawerKrakenKeys"></div>`;
  renderKrakenKeysControls($("#drawerKrakenKeys"), {
    compact: true,
    onChanged: () => renderSettings(),
  });
  $("#drawerSyncCapBtn")?.addEventListener("click", async () => {
    const res = await api("/api/portfolio/sync-capital", { method: "POST" }).catch(() => null);
    if (res?.settings) {
      state.settings = res.settings;
      onCrashSettingsUpdated(state.settings);
      onPortfolioSettingsUpdated(state.settings);
      renderSettings();
    }
  });
}

function openDrawer(on) {
  $("#drawer").classList.toggle("open", on);
  $("#drawer").setAttribute("aria-hidden", String(!on));
  $("#scrim").hidden = !on;
  if (on) renderSettings();
}

// ---------- Sunday trades (weekend reversal) ----------
const TZ = Intl.DateTimeFormat().resolvedOptions().timeZone;
const fmtWhen = (ts, withDay = true) => new Date(ts * 1000).toLocaleString([], { ...(withDay ? { weekday: "short", day: "numeric", month: "short" } : {}), hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const fmtTime = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
function fmtIn(sec) {
  if (sec <= 0) return "now";
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  return d ? `${d}d ${h}h` : h ? `${h}h ${String(m).padStart(2, "0")}m` : `${m}m`;
}

const WK_STATUS_META = {
  weekday: { pill: "Weekday Preview", cls: "weekday", cdLbl: "Window opens in" },
  waiting: { pill: "Weekend Waiting", cls: "weekday", cdLbl: "Window opens in" },
  open: { pill: "Window Open", cls: "open", cdLbl: "Window closes in" },
  hold: { pill: "Hold Until Monday", cls: "hold", cdLbl: "Close everything in" },
  holiday: { pill: "US Holiday · No Trade", cls: "holiday", cdLbl: "Next check" },
};

function renderWkTimelineSvg(S, now) {
  const W = 900;
  const H = 64;
  const padX = 56;
  const trackW = W - padX * 2;
  const y = 26;
  const nodes = [
    { fr: 0.0, ts: S.fri_close, lbl: "Fri Close", sub: fmtWhen(S.fri_close), key: false },
    { fr: 0.36, ts: S.window_open, lbl: "Opens", sub: fmtWhen(S.window_open), key: false },
    { fr: 0.58, ts: S.best_from, lbl: "Sweet Spot", sub: fmtTime(S.best_from), key: true },
    { fr: 0.72, ts: S.window_close, lbl: "Cutoff", sub: fmtTime(S.window_close), key: false },
    { fr: 1.0, ts: S.exit, lbl: "Exit All", sub: fmtWhen(S.exit), key: true },
  ];

  let nowFrac = 0;
  if (now > S.fri_close) {
    nowFrac = 1.0;
    for (let i = 0; i < nodes.length - 1; i++) {
      const a = nodes[i];
      const b = nodes[i + 1];
      if (now <= b.ts) {
        const seg = Math.max(1, b.ts - a.ts);
        nowFrac = a.fr + ((now - a.ts) / seg) * (b.fr - a.fr);
        break;
      }
    }
  }

  const isHoliday = S.status === "holiday";
  const nowX = padX + trackW * nowFrac;
  const sweetStart = padX + trackW * 0.58;
  const sweetEnd = padX + trackW * 0.72;
  const fillCol = S.status === "open" ? "var(--up)" : S.status === "hold" ? "var(--blue)" : "var(--faint)";

  let svg = `
    <rect x="${padX}" y="${y - 2}" width="${trackW}" height="4" rx="0" fill="var(--panel-3)"/>
    <rect x="${sweetStart}" y="${y - 4}" width="${sweetEnd - sweetStart}" height="8" rx="0" fill="rgba(74, 222, 128, 0.18)" stroke="var(--up)" stroke-width="0.9"/>
  `;
  if (!isHoliday && nowFrac > 0) {
    svg += `<rect x="${padX}" y="${y - 2}" width="${Math.max(4, nowX - padX)}" height="4" rx="0" fill="${fillCol}"/>`;
  }
  nodes.forEach((n) => {
    const nx = padX + trackW * n.fr;
    const done = !isHoliday && now >= n.ts;
    const dotCol = done ? fillCol : n.key ? "var(--mute)" : "var(--faint)";
    svg += `<circle cx="${nx}" cy="${y}" r="${n.key ? 3.5 : 2.8}" fill="${dotCol}" stroke="var(--panel)" stroke-width="1.4"/>`;
    svg += `<text x="${nx}" y="${y + 17}" text-anchor="middle" fill="${done ? "var(--text)" : "var(--mute)"}" font-size="10.5" font-weight="${n.key ? "600" : "500"}">${esc(n.lbl)}</text>`;
    svg += `<text x="${nx}" y="${y + 30}" text-anchor="middle" fill="var(--faint)" font-family="var(--f-mono)" font-size="9">${esc(n.sub)}</text>`;
  });
  if (!isHoliday) {
    svg += `<circle cx="${nowX}" cy="${y}" r="5.5" fill="${fillCol}" fill-opacity="0.25"/>`;
    svg += `<circle cx="${nowX}" cy="${y}" r="3" fill="var(--text)"/>`;
    svg += `<rect x="${nowX - 18}" y="2" width="36" height="14" rx="0" fill="${fillCol}"/>`;
    svg += `<text x="${nowX}" y="12" text-anchor="middle" fill="var(--bg)" font-family="var(--f-mono)" font-size="9" font-weight="600">NOW</text>`;
  }
  return `<svg class="wk-tl-svg" viewBox="0 0 ${W} ${H}">${svg}</svg>`;
}

function renderWkPayoffSvg(totRev, totEv, totLoss, capEur) {
  const cap30 = Math.max(5, Number(capEur || 200) * 0.3);
  const maxAbs = Math.max(cap30, totRev, Math.abs(totLoss), 15);
  const cx = 112;
  const halfW = 104;
  const items = [
    { lbl: "If Reverts", val: totRev, col: "var(--up)" },
    { lbl: "Expected EV", val: totEv, col: "#7dd3fc" },
    { lbl: "All Stops Hit", val: -totLoss, col: "var(--down)" },
  ];
  const capX = cx - (cap30 / maxAbs) * halfW;
  let svg = `<line x1="${cx}" y1="4" x2="${cx}" y2="70" stroke="var(--line-strong)" stroke-width="1"/>`;
  svg += `<line x1="${capX}" y1="4" x2="${capX}" y2="64" stroke="var(--warn)" stroke-width="1" stroke-dasharray="3 2"/>`;
  svg += `<text x="${capX}" y="72" text-anchor="middle" fill="var(--warn)" font-family="var(--f-mono)" font-size="8.5">30% cap</text>`;

  items.forEach((it, i) => {
    const y = 7 + i * 21;
    const w = Math.max(4, (Math.abs(it.val) / maxAbs) * halfW);
    const pos = it.val >= 0;
    const bx = pos ? cx + 1 : cx - w - 1;
    const tx = pos ? bx + w + 5 : bx - 5;
    svg += `<text x="2" y="${y + 10}" fill="var(--mute)" font-size="10">${it.lbl}</text>`;
    svg += `<rect x="${bx}" y="${y + 1}" width="${w}" height="11" rx="0" fill="${it.col}"/>`;
    svg += `<text x="${tx}" y="${y + 10}" text-anchor="${pos ? "start" : "end"}" fill="${it.col}" font-family="var(--f-mono)" font-size="10">${fmtSignedEur(it.val)}</text>`;
  });
  return `<svg class="wk-payoff-svg" viewBox="0 0 280 74">${svg}</svg>`;
}

function renderWkEvidenceCard(ev) {
  const winPct = Math.round(Number(ev.green_rate || 0) * 100);
  const r = 24;
  const cx = 36;
  const cy = 36;
  const C = 2 * Math.PI * r;
  const train = Number(ev.train_net_pct ?? 0.25);
  const holdout = Number(ev.holdout_net_pct ?? 2.29);
  const maxBar = Math.max(2.5, Math.abs(train), Math.abs(holdout));
  const w1 = Math.max(6, Math.round((Math.abs(train) / maxBar) * 64));
  const w2 = Math.max(6, Math.round((Math.abs(holdout) / maxBar) * 64));
  let ticks = "";
  for (let a = 0; a < 360; a += 30) {
    const rad = (a * Math.PI) / 180;
    ticks += `<line x1="${(cx + Math.cos(rad) * (r + 3.5)).toFixed(1)}" y1="${(cy + Math.sin(rad) * (r + 3.5)).toFixed(1)}" x2="${(cx + Math.cos(rad) * (r + 5.5)).toFixed(1)}" y2="${(cy + Math.sin(rad) * (r + 5.5)).toFixed(1)}" stroke="var(--line-strong)" stroke-width="1"/>`;
  }

  return `<div class="wk-ev-wrap">
    <svg width="72" height="72" viewBox="0 0 72 72" style="flex-shrink:0">
      ${ticks}
      <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="var(--panel-3)" stroke-width="4"/>
      <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="var(--up)" stroke-width="4" stroke-linecap="butt" stroke-dasharray="${((winPct / 100) * C).toFixed(2)} ${C.toFixed(2)}" transform="rotate(-90 ${cx} ${cy})"/>
      <text x="${cx}" y="${cy + 3}" text-anchor="middle" fill="var(--text)" font-family="var(--f-mono)" font-size="14" font-weight="600">${winPct}%</text>
      <text x="${cx}" y="${cy + 13}" text-anchor="middle" fill="var(--faint)" font-family="var(--f-mono)" font-size="7.5">GREEN</text>
    </svg>
    <svg class="wk-regime-svg" viewBox="0 0 195 72">
      <text x="0" y="14" fill="var(--mute)" font-size="10">Nov–Jul</text>
      <rect x="64" y="5" width="${w1}" height="10" rx="0" fill="var(--faint)"/>
      <text x="${69 + w1}" y="14" fill="var(--mute)" font-family="var(--f-mono)" font-size="10">${train >= 0 ? "+" : ""}${train}%</text>

      <text x="0" y="37" fill="var(--text)" font-size="10" font-weight="600">Aug–Nov</text>
      <rect x="64" y="28" width="${w2}" height="10" rx="0" fill="var(--up)"/>
      <text x="${69 + w2}" y="37" fill="var(--up)" font-family="var(--f-mono)" font-size="10" font-weight="600">${holdout >= 0 ? "+" : ""}${holdout}%</text>

      <text x="0" y="62" fill="var(--faint)" font-family="var(--f-mono)" font-size="9.5">${ev.trades} trades · avg <tspan fill="var(--up)">+${ev.net_per_trade_pct}%</tspan> · worst <tspan fill="var(--down)">${ev.worst_pct}%</tspan></text>
    </svg>
  </div>`;
}

function renderWkDriftScannerSvg(rows) {
  const moved = rows.filter((r) => r.move != null);
  if (!moved.length) {
    return `<div class="mini muted" style="padding:10px 2px">Waiting for Friday's close to measure weekend drift.</div>`;
  }
  const shown = state.wkShowAllDrift ? moved : moved.slice(0, 14);
  const W = 820;
  const rowH = 22;
  const topPad = 24;
  const botPad = 8;
  const H = topPad + shown.length * rowH + botPad;
  const cx = 430;
  const maxPct = Math.max(3.5, ...shown.map((r) => Math.abs(r.move * 100) * 1.15));
  const halfW = 290;
  const xOf = (mvPct) => cx + Math.max(-1, Math.min(1, mvPct / maxPct)) * halfW;
  const xM1 = xOf(-1);
  const xP1 = xOf(1);

  let svg = `
    <rect x="${xM1}" y="${topPad}" width="${xP1 - xM1}" height="${shown.length * rowH}" fill="var(--panel-2)" fill-opacity="0.5"/>
    <line x1="${cx}" y1="${topPad}" x2="${cx}" y2="${H - botPad}" stroke="var(--line-strong)" stroke-width="1"/>
    <line x1="${xM1}" y1="${topPad - 4}" x2="${xM1}" y2="${H - botPad}" stroke="var(--up)" stroke-width="1" stroke-dasharray="3 3"/>
    <line x1="${xP1}" y1="${topPad - 4}" x2="${xP1}" y2="${H - botPad}" stroke="var(--down)" stroke-width="1" stroke-dasharray="3 3"/>
    <text x="${xM1}" y="14" text-anchor="middle" fill="var(--up)" font-family="var(--f-mono)" font-size="9.5" font-weight="600">−1% FADE LONG</text>
    <text x="${cx}" y="14" text-anchor="middle" fill="var(--faint)" font-family="var(--f-mono)" font-size="9">±1% NOISE</text>
    <text x="${xP1}" y="14" text-anchor="middle" fill="var(--down)" font-family="var(--f-mono)" font-size="9.5" font-weight="600">+1% FADE SHORT</text>
  `;

  shown.forEach((r, i) => {
    const mvPct = r.move * 100;
    const y = topPad + i * rowH;
    const barX = mvPct >= 0 ? cx : xOf(mvPct);
    const barW = Math.max(3, Math.abs(xOf(mvPct) - cx));
    const active = Boolean(r.in_book);
    const col = !active ? "var(--faint)" : r.signal === "short" ? "var(--down)" : "var(--up)";
    const lblX = mvPct >= 0 ? barX + barW + 6 : barX - 6;
    const anchor = mvPct >= 0 ? "start" : "end";
    svg += `<g class="${active ? "wk-drift-row" : ""}" ${active ? `data-wk-jump-ticket="${esc(r.symbol)}"` : ""}>
      <rect class="wk-hit-bg" x="0" y="${y}" width="${W}" height="${rowH}" fill="transparent" rx="0"/>
      <text x="12" y="${y + 15}" fill="${active ? "var(--text)" : "var(--faint)"}" font-family="var(--f-mono)" font-size="10.5" font-weight="${active ? "600" : "400"}">${esc(r.display)}</text>
      <text x="72" y="${y + 15}" fill="var(--faint)" font-size="10">${esc((r.name || "").slice(0, 14))}</text>
      <rect x="${barX}" y="${y + 5}" width="${barW}" height="12" rx="0" fill="${col}" fill-opacity="${active ? "0.88" : "0.45"}"/>
      <text x="${lblX}" y="${y + 14.5}" text-anchor="${anchor}" fill="${active ? col : "var(--faint)"}" font-family="var(--f-mono)" font-size="10" font-weight="${active ? "600" : "400"}">${fmtPct(mvPct, 2, true)}${active ? ` · ${r.signal.toUpperCase()}` : ""}</text>
    </g>`;
  });
  return `<svg class="wk-drift-svg" viewBox="0 0 ${W} ${H}">${svg}</svg>`;
}

function renderWkSnapbackSvg(r) {
  const p = r.plan;
  if (!r.fri_close || !r.price || !p?.stop) return "";
  const W = 330;
  const H = 62;
  const padL = 34;
  const padR = 34;
  const barY = 30;
  const pts = [
    { lbl: "Fri", val: r.fri_close, col: "var(--up)", pos: "bot" },
    { lbl: "Now", val: r.price, col: "var(--text)", pos: "top" },
    { lbl: "Stop", val: p.stop, col: "var(--down)", pos: "bot" },
  ];
  const lo = Math.min(...pts.map((pt) => pt.val));
  const hi = Math.max(...pts.map((pt) => pt.val));
  const span = hi - lo || 1;
  const xOf = (v) => padL + ((v - lo) / span) * (W - padL - padR);

  const xFri = xOf(r.fri_close);
  const xNow = xOf(r.price);
  const xStop = xOf(p.stop);
  const snapX = Math.min(xFri, xNow);
  const snapW = Math.abs(xFri - xNow);
  const riskX = Math.min(xNow, xStop);
  const riskW = Math.abs(xStop - xNow);
  const dir = xFri < xNow ? -1 : 1;
  const ax1 = xNow + dir * 4;
  const ax2 = xFri - dir * 5;

  let svg = `
    <rect x="${padL}" y="${barY - 3}" width="${W - padL - padR}" height="6" rx="0" fill="var(--panel-2)"/>
    <rect x="${snapX}" y="${barY - 3}" width="${Math.max(4, snapW)}" height="6" rx="0" fill="rgba(74, 222, 128, 0.35)"/>
    <rect x="${riskX}" y="${barY - 3}" width="${Math.max(4, riskW)}" height="6" rx="0" fill="rgba(248, 113, 113, 0.30)"/>
    <line x1="${ax1}" y1="${barY}" x2="${ax2}" y2="${barY}" stroke="var(--up)" stroke-width="1.5"/>
    <polygon points="${xFri - dir * 2},${barY} ${xFri - dir * 7},${barY - 3.5} ${xFri - dir * 7},${barY + 3.5}" fill="var(--up)"/>
  `;
  pts.forEach((pt) => {
    const px = xOf(pt.val);
    const ly = pt.pos === "top" ? barY - 11 : barY + 18;
    svg += `<circle cx="${px}" cy="${barY}" r="3" fill="${pt.col}" stroke="var(--bg)" stroke-width="1.3"/>`;
    svg += `<text x="${px}" y="${ly}" text-anchor="middle" fill="${pt.col}" font-family="var(--f-mono)" font-size="9" font-weight="600">${pt.lbl} $${fmtPx(pt.val)}</text>`;
  });
  return `<svg class="wk-snap-svg" viewBox="0 0 ${W} ${H}">${svg}</svg>`;
}

async function renderWeekend(force = false) {
  const el = $("#weekendView");
  if (!state.weekend || force) {
    if (!state.weekend) el.innerHTML = `<p class="muted" style="padding:16px">Loading…</p>`;
    const res = await api("/api/weekend");
    state.weekend = res;
    if (!res.latest || res.latest.schedule.fri_close !== res.schedule.fri_close || force) {
      state.weekend.latest = await api("/api/weekend/scan", { method: "POST" });
    }
  }
  drawWeekendView();
}

function drawWeekendView() {
  const el = $("#weekendView");
  if (!el || !state.weekend?.latest) return;
  const L = state.weekend.latest;
  const S = L.schedule;
  const now = Date.now() / 1000;
  const st = S.status;
  const meta = WK_STATUS_META[st] || WK_STATUS_META.weekday;
  const next = st === "weekday" || st === "waiting"
    ? [meta.cdLbl, S.window_open]
    : st === "open"
      ? [meta.cdLbl, S.window_close]
      : st === "hold"
        ? [meta.cdLbl, S.exit]
        : null;

  const book = L.rows.filter((r) => r.in_book);
  const preview = !L.actionable;
  const isHoliday = st === "holiday";
  const sameSide = book.length >= 3 && book.filter((r) => r.signal === book[0].signal).length / book.length >= 0.75;
  const shortN = book.filter((r) => r.signal === "short").length;
  const longN = book.filter((r) => r.signal === "long").length;

  const pf = getPortfolioState();
  const derivLookup = pf?.lookup?.deriv_by_symbol || {};
  const matchedOpen = L.rows.map((r) => derivLookup[r.symbol]).filter(Boolean);

  const totRev = book.reduce((acc, r) => {
    const p = r.plan;
    return acc + (p ? p.notional_eur * Math.abs(r.move || 0) - (p.notional_eur * p.cost_pct) / 100 : 0);
  }, 0);

  const movedCount = L.rows.filter((r) => r.move != null).length;
  const visibleRows = L.rows.filter((r) => {
    if (state.wkTableFilter === "book") return Boolean(r.in_book);
    if (state.wkTableFilter === "other") return !r.in_book;
    return true;
  });
  const maxRowMove = Math.max(2.0, ...L.rows.map((r) => Math.abs((r.move || 0) * 100)));

  el.innerHTML = `
    <div class="wk-shell">
      <section class="wk-card wk-toolbar ${esc(st)}">
        <div class="wk-tb-left">
          <h1>Sunday Trades</h1>
          <span class="wk-status-pill ${esc(meta.cls)}">${esc(meta.pill)}</span>
          ${helpBtn("wk_strategy")}
        </div>
        <div class="wk-countdown">
          ${next
            ? `<span class="k">${esc(next[0])}</span><span class="v" data-countdown="${next[1]}">${fmtIn(next[1] - now)}</span><span class="s">· ${fmtWhen(next[1])} (${esc(TZ)})</span>`
            : `<span class="k">NYSE Closed</span><span class="s">Next check next Friday</span>`}
        </div>
        <div class="wk-tb-right">
          ${book.length ? `<button type="button" class="${L.actionable ? "scan" : "ghost"}" id="wkOpenBookBtn">${icon("bolt")}Open Book (${book.length}) + Stops</button>` : ""}
          ${matchedOpen.length ? `<button type="button" class="mini-btn act-danger" id="wkCloseBookBtn" style="padding:6px 10px">Close Open (${matchedOpen.length})</button>` : ""}
          <button type="button" class="ghost" id="wkCheck">${icon("refresh")}Check Moves</button>
        </div>
      </section>

      <div class="wk-note warn-t" id="wkError" aria-live="polite"></div>

      <section class="wk-card wk-timeline-card">
        <div class="wk-card-head">
          <span class="lbl">Weekend Cycle ${helpBtn("wk_timeline")}</span>
          <span class="mini muted">Green zone = best entry before Sunday futures reopen · checked ${fmtWhen(L.scanned_at)}</span>
        </div>
        ${renderWkTimelineSvg(S, now)}
      </section>

      ${isHoliday ? `
        <section class="wk-card wk-holiday-box">
          <h2>No trade this weekend</h2>
          <p class="mini muted">A US market holiday falls next to this weekend, so Wall Street reopening timing is skipped.</p>
        </section>
      ` : `
        <section class="wk-vis-grid">
          <div class="wk-vis-card">
            <div class="wk-card-head">
              <span class="lbl">Book Risk &amp; Reward ${helpBtn("wk_book")}</span>
              ${book.length ? `<span class="wk-pill-up">EV ${fmtSignedEur(L.book.ev_eur)}</span>` : `<span class="wk-arch-pill">No trades</span>`}
            </div>
            <div class="wk-vis-big">
              <span>${book.length} Trade${book.length === 1 ? "" : "s"}</span>
              <span class="mini muted">${shortN} Short · ${longN} Long</span>
            </div>
            ${book.length
              ? renderWkPayoffSvg(totRev, L.book.ev_eur || 0, L.book.max_loss_eur || 0, L.book.capital_eur || 200)
              : `<div class="mini muted" style="padding:14px 0">No contract moved more than 1% since Friday's close.</div>`}
          </div>

          <div class="wk-vis-card">
            <div class="wk-card-head">
              <span class="lbl">1-Year Evidence ${helpBtn("wk_evidence")}</span>
              <span class="wk-pill-warn">Start small</span>
            </div>
            ${renderWkEvidenceCard(L.evidence)}
          </div>
        </section>

        <section class="wk-card wk-drift-card">
          <div class="wk-card-head">
            <span class="lbl">Weekend Drift Scanner (±1% Threshold) ${helpBtn("wk_drift")}</span>
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
              ${sameSide
                ? `<span class="wk-pill-warn">${book.filter((r) => r.signal === book[0].signal).length}/${book.length} same side (${book[0].signal.toUpperCase()})</span>`
                : book.length
                  ? `<span class="wk-arch-pill">${shortN}S / ${longN}L · Click bar to jump</span>`
                  : ""}
              ${movedCount > 14 ? `<button type="button" class="mini-btn" id="wkDriftToggleBtn">${state.wkShowAllDrift ? "Top 14" : `Show all (${movedCount})`}</button>` : ""}
            </div>
          </div>
          ${renderWkDriftScannerSvg(L.rows)}
        </section>

        <section class="wk-tickets-sec">
          <div class="wk-tickets-head">
            <h2>${preview ? "Preview: Qualifying Moves" : "Positions to Open Now"}</h2>
            <span class="mini muted">${book.length ? (preview ? `Preview only · re-check after ${fmtWhen(S.window_open)}` : `Open at market · 3× stop · exit ${fmtWhen(S.exit)}`) : "Threshold: >1% move since Friday close"}</span>
          </div>
          ${book.length
            ? `<div class="wk-tickets">${book.map((r) => wkTicket(r, S, preview, derivLookup)).join("")}</div>`
            : `<div class="wk-card" style="padding:18px;text-align:center"><span class="mini muted">Nothing moved more than 1% since Friday's close.</span></div>`}
        </section>

        <section class="wk-card wk-board">
          <div class="wk-filters">
            <b>All Stock &amp; Index Perps</b>
            <div class="chips">
              <button type="button" data-wk-tfilter="all" class="${state.wkTableFilter === "all" ? "on" : ""}">All (${L.rows.length})</button>
              <button type="button" data-wk-tfilter="book" class="${state.wkTableFilter === "book" ? "on" : ""}">In Book (${book.length})</button>
              <button type="button" data-wk-tfilter="other" class="${state.wkTableFilter === "other" ? "on" : ""}">Other (${L.rows.length - book.length})</button>
            </div>
            <span class="count">${visibleRows.length}/${L.rows.length}</span>
          </div>
          <div class="table-wrap">
            <table class="kv wk-kv">
              <tr><th>Contract</th><th class="num">Fri Close</th><th class="num">Now</th><th class="num">Move</th><th>Status</th></tr>
              ${visibleRows.map((r) => {
                const held = derivLookup[r.symbol];
                const heldBadge = held ? ` <span class="held-tag ${held.side}">HELD ${held.side.toUpperCase()} (${fmtSignedEur(held.unrealized_pnl_eur)})</span>` : "";
                const mvPct = r.move != null ? r.move * 100 : null;
                const barW = mvPct != null ? Math.min(48, Math.max(3, (Math.abs(mvPct) / maxRowMove) * 48)) : 0;
                const barLeft = mvPct != null ? (mvPct >= 0 ? 50 : 50 - barW) : 50;
                const barCol = !r.in_book ? "var(--faint)" : r.signal === "short" ? "var(--down)" : "var(--up)";
                const reasonShort = r.move == null ? "No ref" : Math.abs(mvPct) <= 1.0 ? "Under ±1%" : (r.reason || "Skipped");
                return `<tr class="${r.in_book ? "" : "dim"}">
                  <td><b>${esc(r.display)}</b> <span class="muted">${esc(r.name || "")}</span>${heldBadge}</td>
                  <td class="num">${r.fri_close ? `$${fmtPx(r.fri_close)}` : "–"}</td>
                  <td class="num">$${fmtPx(r.price)}</td>
                  <td class="num">
                    <div class="wk-move-cell">
                      <span class="${mvPct == null ? "" : mvPct > 0 ? "up" : "down"}">${mvPct == null ? "–" : fmtPct(mvPct, 2, true)}</span>
                      ${mvPct != null ? `<div class="wk-move-track"><span class="wk-move-zero"></span><span class="wk-move-fill" style="left:${barLeft}%;width:${barW}%;background:${barCol}"></span></div>` : ""}
                    </div>
                  </td>
                  <td>${r.in_book ? `<span class="side ${r.signal}">${r.signal.toUpperCase()}</span>` : `<span class="wk-arch-pill" title="${esc(r.reason || "")}">${esc(reasonShort)}</span>`}</td>
                </tr>`;
              }).join("")}
            </table>
          </div>
        </section>
      `}
    </div>
  `;

  $$("[data-wk-pfjump]", el).forEach((btn) =>
    btn.addEventListener("click", () => {
      switchView("portfolio");
      jumpToPortfolioPosition(btn.dataset.wkPfjump);
    })
  );
  const openWkModal = (sym, mode = "open_perp") => {
    const row = L.rows.find((x) => x.symbol === sym);
    if (!row || !row.plan) return;
    openTradeModal({
      venue: "derivatives",
      symbol: row.symbol,
      mode,
      side: mode === "close_reduce" ? (derivLookup[sym]?.side || row.signal) : row.signal,
      defaults: mode === "close_reduce" ? {} : {
        entry: row.price,
        stop_loss: row.plan.stop,
        take_profit: null,
        margin_eur: row.plan.margin_eur,
        leverage: row.plan.leverage,
      },
      onExecuted: applyTradePortfolioUpdate,
    });
  };
  $$("[data-wk-qopen]", el).forEach((btn) =>
    btn.addEventListener("click", async () => {
      const row = L.rows.find((x) => x.symbol === btn.dataset.wkQopen);
      if (!row || !row.plan) return;
      await quickExecute(
        "/api/trade/deriv/open",
        {
          symbol: row.symbol,
          side: row.signal,
          size: row.plan.qty,
          order_type: "mkt",
          leverage: row.plan.leverage,
          stop_loss: row.plan.stop,
          trigger_signal: "mark",
        },
        { label: `Sunday Trade ${row.display} ${row.signal.toUpperCase()} + SL`, onSuccess: (res) => applyTradePortfolioUpdate(res.portfolio) }
      ).catch(() => {});
    })
  );
  $$("[data-wk-modal]", el).forEach((btn) => btn.addEventListener("click", () => openWkModal(btn.dataset.wkModal, "open_perp")));
  $$("[data-wk-close]", el).forEach((btn) => btn.addEventListener("click", () => openWkModal(btn.dataset.wkClose, "close_reduce")));
  $("#wkOpenBookBtn")?.addEventListener("click", async () => {
    for (const row of book) {
      await quickExecute(
        "/api/trade/deriv/open",
        {
          symbol: row.symbol,
          side: row.signal,
          size: row.plan.qty,
          order_type: "mkt",
          leverage: row.plan.leverage,
          stop_loss: row.plan.stop,
          trigger_signal: "mark",
        },
        { label: `Sunday Book ${row.display} ${row.signal.toUpperCase()}`, onSuccess: (res) => applyTradePortfolioUpdate(res.portfolio) }
      ).catch(() => {});
    }
  });
  $("#wkCloseBookBtn")?.addEventListener("click", async () => {
    for (const pos of matchedOpen) {
      await quickExecute(
        "/api/trade/deriv/close",
        { symbol: pos.symbol, side: pos.side, size: pos.size, portion_pct: 100, order_type: "mkt" },
        { label: `Close ${pos.display}`, onSuccess: (res) => applyTradePortfolioUpdate(res.portfolio) }
      ).catch(() => {});
    }
  });
  $("#wkCheck")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.classList.add("running");
    btn.textContent = "Checking…";
    await renderWeekend(true).catch((err) => {
      btn.classList.remove("running");
      btn.innerHTML = `${icon("refresh")}Check Moves`;
      $("#wkError").textContent = `Check failed: ${err.message}`;
    });
  });
  $$("[data-wk-jump-ticket]", el).forEach((g) =>
    g.addEventListener("click", () => {
      const sym = g.dataset.wkJumpTicket;
      state.wkFlashSym = sym;
      drawWeekendView();
      document.getElementById(`wkTicket_${sym}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
    })
  );
  $$("[data-wk-tfilter]", el).forEach((b) =>
    b.addEventListener("click", () => {
      state.wkTableFilter = b.dataset.wkTfilter;
      drawWeekendView();
    })
  );
  $("#wkDriftToggleBtn", el)?.addEventListener("click", () => {
    state.wkShowAllDrift = !state.wkShowAllDrift;
    drawWeekendView();
  });

  clearInterval(state.wkTimer);
  state.wkTimer = setInterval(() => {
    const t = Date.now() / 1000;
    $$("[data-countdown]").forEach((n) => { n.textContent = fmtIn(Number(n.dataset.countdown) - t); });
    const cur = state.weekend?.latest?.schedule;
    if (cur && ["window_open", "window_close", "exit"].some((k) => cur[k] <= t && cur[k] > t - 30)) renderWeekend(true);
  }, 15000);
}

function wkTicket(r, S, preview, derivLookup = {}) {
  const p = r.plan;
  const sg = r.signal === "short" ? -1 : 1;
  const back = p.notional_eur * Math.abs(r.move) - (p.notional_eur * p.cost_pct) / 100;
  const held = derivLookup[r.symbol];
  let krakenStrip = "";
  if (held) {
    const same = held.side === r.signal;
    krakenStrip = `<div class="wk-k-match ${same ? "same" : "conflict"}">
      <span>${same ? `${icon("check")} Held: <b>${held.side.toUpperCase()}</b> ${held.leverage}× · ${fmtSignedEur(held.unrealized_pnl_eur)}` : `${icon("warn")} Conflict: holding <b>${held.side.toUpperCase()}</b>`}</span>
      <button type="button" class="mini-btn" data-wk-pfjump="${esc(r.symbol)}">Portfolio →</button>
    </div>`;
  }
  return `<div class="wk-ticket ${r.signal} ${state.wkFlashSym === r.symbol ? "flash" : ""}" id="wkTicket_${esc(r.symbol)}">
    <div class="wk-t-head">
      <div class="wk-t-id">
        <b>${esc(r.display)}</b>
        <span class="muted">${esc(r.name || "")}</span>
        <span class="side ${r.signal}">${r.signal.toUpperCase()}</span>
        <span class="mini muted">${p.leverage}×</span>
      </div>
      <b class="${r.move > 0 ? "up" : "down"}">${fmtPct(r.move * 100, 2, true)}</b>
    </div>
    ${krakenStrip}
    <div class="wk-snap-box">
      <div class="wk-snap-top">
        <span>Snapback Map ${helpBtn("wk_snapback")}</span>
        <span>${r.signal === "short" ? "Fade move back down" : "Fade drop back up"} · Liq $${fmtPx(p.liquidation)}</span>
      </div>
      ${renderWkSnapbackSvg(r)}
    </div>
    <div class="wk-stat-4">
      <div><div class="k">Margin ${helpBtn("wk_margin")}</div><div class="v">${fmtEur(p.margin_eur, 0)}</div><div class="s">${fmtEur(p.notional_eur, 0)} size</div></div>
      <div><div class="k">If Reverts ${helpBtn("wk_reverts")}</div><div class="v up">${fmtSignedEur(back)}</div><div class="s">at Fri close</div></div>
      <div><div class="k">Expected ${helpBtn("wk_ev")}</div><div class="v ${cls(p.ev_eur)}">${fmtSignedEur(p.ev_eur)}</div><div class="s">avg net</div></div>
      <div><div class="k">Loss @ SL ${helpBtn("wk_stop_loss")}</div><div class="v down">−${fmtEur(p.max_loss_eur)}</div><div class="s">${sg > 0 ? "−" : "+"}${p.stop_pct.toFixed(1)}% stop</div></div>
    </div>
    <div class="wk-t-acts">
      <button type="button" class="mini-btn act-primary" data-wk-qopen="${esc(r.symbol)}">${icon("bolt")}Quick ${r.signal.toUpperCase()} + Stop</button>
      <button type="button" class="mini-btn" data-wk-modal="${esc(r.symbol)}">Customize &amp; Chart →</button>
      ${held ? `<button type="button" class="mini-btn act-danger" data-wk-close="${esc(r.symbol)}">Close…</button>` : ""}
    </div>
  </div>`;
}

// ---------- wiring ----------
function bind() {
  initHelpSystem();
  $("#settingsBtn").addEventListener("click", () => openDrawer(true));
  $("#closeDrawer").addEventListener("click", () => openDrawer(false));
  $("#scrim").addEventListener("click", () => openDrawer(false));
  $("#headerPfPill")?.addEventListener("click", () => switchView("portfolio"));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") openDrawer(false); });
  $("#settingsForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const patch = {};
    for (const [, fields] of SETTINGS_FORM) {
      for (const [key, , type] of fields) {
        patch[key] = type === "checkbox" ? fd.has(key) : fd.get(key);
      }
    }
    state.settings = await api("/api/settings", { method: "POST", body: JSON.stringify(patch) });
    openDrawer(false);
    onCrashSettingsUpdated(state.settings);
    onPortfolioSettingsUpdated(state.settings);
    if (state.activeView === "weekend") await renderWeekend(true);
  });
  $$(".view").forEach((b) => b.addEventListener("click", () => switchView(b.dataset.view)));
}

bind();
state.settings = await api("/api/settings");

function applyTradePortfolioUpdate(pf) {
  if (!pf) return;
  applyLivePortfolioData(pf);
  updateHeaderPortfolioPill(pf);
  setPortfolioData(pf);
  if (state.activeView === "weekend") renderWeekend();
}

const handleOpenModalFromView = (spec) => {
  openTradeModal({
    ...spec,
    onExecuted: (pf) => {
      applyTradePortfolioUpdate(pf);
      if (spec.onExecuted) spec.onExecuted(pf);
    },
  });
};

const handleQuickExecFromView = (endpoint, body, opts = {}) =>
  quickExecute(endpoint, body, {
    ...opts,
    onSuccess: async (res) => {
      if (res?.portfolio) applyTradePortfolioUpdate(res.portfolio);
      if (opts.onSuccess) await opts.onSuccess(res);
    },
  }).catch(() => {});

setCrashHandlers({
  onScanDone: async () => {
    await onCrashScanCompleted();
  },
  onOpenPortfolioPosition: (symbol) => {
    switchView("portfolio");
    jumpToPortfolioPosition(symbol);
  },
  onOpenTradeModal: handleOpenModalFromView,
  onQuickExecute: handleQuickExecFromView,
});

initPortfolio({
  onPortfolioUpdated: (pf) => {
    updateHeaderPortfolioPill(pf);
    setPortfolioData(pf);
    if (state.activeView === "weekend") renderWeekend();
  },
  onInspectInCrash: async (symbol) => {
    switchView("crash");
    await openCrashResearch(symbol);
  },
  onRunCrashScan: async () => {
    switchView("crash");
    await triggerCrashScanFromExternal();
  },
  onSettingsSynced: (newSettings) => {
    state.settings = newSettings;
    onCrashSettingsUpdated(newSettings);
    onPortfolioSettingsUpdated(newSettings);
  },
  onOpenTradeModal: handleOpenModalFromView,
  onQuickExecute: handleQuickExecFromView,
});

initCrash();
