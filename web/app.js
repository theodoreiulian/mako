// Remora UI: Portfolio Manager (default), Sunday trades, and Crash dips. Vanilla ES module, no build step.
import { icon } from "/static/icons.js";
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

const state = { settings: null, weekend: null, wkTimer: null, activeView: "portfolio" };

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
  crash: "Remora · Crash dips",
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
    ["max_positions", "Max open positions", "number", "Used by the perpetuals crash book"],
    ["risk_profile", "Risk profile", ["conservative", "balanced", "growth"], "growth = ¼ Kelly, ≤3% of capital lost per stop"],
    ["max_portfolio_margin_pct", "Max share of capital as margin", "number"],
  ]],
  ["Spot xStocks (Crash Dips)", [
    ["spot_capital_eur", "Spot capital (€)", "number", "Zero-leverage Kraken xStocks dip budget"],
    ["spot_fee_pct", "Kraken Spot fee", "number", "0.0026 = 0.26% taker / 0.0016 maker"],
    ["crash_scan_scope", "Default crash scope", ["core", "all"], "core = ~85 major liquid stocks/ETFs; all = all 178 Spot xStocks"],
  ]],
  ["Portfolio Manager", [
    ["portfolio_view_mode", "Default venue view", ["all", "spot", "derivatives"]],
    ["portfolio_hide_dust", "Hide spot dust (<1 €)", "checkbox"],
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
  slot.innerHTML = `<div class="drawer-k-head"><h3>Kraken Pro Read-Only API</h3><button type="button" class="mini-btn" id="drawerSyncCapBtn">Sync Capital from Kraken</button></div><div id="drawerKrakenKeys"></div>`;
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

const WK_STATUS = {
  weekday: ["Not this week yet", "Starts at Friday's close."],
  waiting: ["Weekend under way", "Nothing to open until Sunday's window."],
  open: ["Window open", "Open the positions below, ideally {best}–{close}."],
  hold: ["Hold until Monday", "Close everything at {exit}."],
  holiday: ["No trade this weekend", "US market holiday next to this weekend."],
};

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
  const L = state.weekend.latest, S = L.schedule;
  const now = Date.now() / 1000;
  const st = S.status;
  const [title, sub] = WK_STATUS[st];
  const subTxt = sub.replace("{best}", fmtTime(S.best_from)).replace("{close}", fmtTime(S.window_close)).replace("{exit}", fmtWhen(S.exit));
  const next = st === "weekday" || st === "waiting" ? ["window opens", S.window_open] : st === "open" ? ["window closes", S.window_close] : st === "hold" ? ["close everything", S.exit] : null;
  const steps = [
    ["Wall Street closes", S.fri_close, "Friday's closing price is the reference.", now >= S.fri_close],
    ["Window opens", S.window_open, "Run a check; trades appear here.", now >= S.window_open],
    ["Best time to open", S.best_from, `Open the positions between ${fmtTime(S.best_from)} and ${fmtTime(S.window_close)}. Later entries did best in the backtest.`, now >= S.best_from, true],
    ["Window closes", S.window_close, `US futures reopen at ${fmtTime(S.futures_open)} and start repricing. Do not open after this.`, now >= S.window_close],
    ["Close everything", S.exit, `One hour after Wall Street opens (${fmtTime(S.market_open)}). Close at market, whatever the P&L.`, now >= S.exit, true],
  ];
  const book = L.rows.filter((r) => r.in_book);
  const preview = !L.actionable;
  const sameSide = book.length >= 3 && book.filter((r) => r.signal === book[0].signal).length / book.length >= 0.75;

  // Kraken Pro Derivatives integration for Sunday Trades
  const pf = getPortfolioState();
  const derivConn = Boolean(pf?.derivatives?.connected);
  const derivAcct = pf?.derivatives?.account || {};
  const derivLookup = pf?.lookup?.deriv_by_symbol || {};
  const matchedOpen = L.rows.map((r) => derivLookup[r.symbol]).filter(Boolean);
  let wkPfHtml = "";
  if (derivConn) {
    const freeMgn = derivAcct.available_margin_eur ?? 0;
    const reqMgn = L.book?.margin_eur || 0;
    const enough = freeMgn >= reqMgn;
    const livePnl = matchedOpen.reduce((acc, p) => acc + (p.unrealized_pnl_eur || 0), 0);
    wkPfHtml = `<div class="wk-pf-bar">
      <div>
        <b>Kraken Derivatives Readiness:</b>
        Available Margin <b class="${enough ? "up" : "down"}">${fmtEur(freeMgn, 2)}</b>
        ${reqMgn > 0 ? `vs <b>${fmtEur(reqMgn, 2)}</b> required (${enough ? `<span class="up">Ready</span>` : `<span class="down">Insufficient free margin</span>`})` : ""}
        ${matchedOpen.length ? ` · <b>${matchedOpen.length}</b> open stock/index perp(s) on Kraken (Live P&amp;L <b class="${cls(livePnl)}">${fmtSignedEur(livePnl)}</b>)` : ""}
      </div>
      <button type="button" class="mini-btn" id="wkOpenPfBtn">Open Portfolio Manager →</button>
    </div>`;
  }

  el.innerHTML = `
    <section class="wk-hero ${st}">
      <div class="wk-lead">
        <div class="wk-kicker">Weekend reversal · stock and index perps</div>
        <h1>${esc(title)}</h1>
        <p>${esc(subTxt)}</p>
      </div>
      <div class="wk-clock">
        ${next ? `<div class="k">${esc(next[0])} in</div><div class="v" data-countdown="${next[1]}">${fmtIn(next[1] - now)}</div><div class="s">${fmtWhen(next[1])}</div>` : ""}
        <div class="s tz">${esc(TZ)}</div>
      </div>
    </section>

    ${wkPfHtml}

    <section class="wk-steps">
      ${steps.map(([name, ts, note, done, key]) => `<div class="wk-step ${done ? "done" : ""} ${key ? "key" : ""}">
        <div class="when">${fmtWhen(ts)}</div><div class="name">${esc(name)}</div><div class="note">${esc(note)}</div></div>`).join("")}
    </section>

    <section class="wk-book">
      <div class="wk-book-head">
        <div>
          <h2>${preview ? "Preview: what would be opened" : "Positions to open now"}</h2>
          <div class="sub">${book.length ? `${book.length} position${book.length > 1 ? "s" : ""} · margin ${fmtEur(L.book.margin_eur, 0)} · all stops hit ${fmtEur(L.book.max_loss_eur)} · expected ${fmtSignedEur(L.book.ev_eur)}` : "Nothing moved more than 1% since Friday."}
            · checked ${fmtWhen(L.scanned_at)}</div>
          ${book.length ? `<div class="wk-howto">Open at market · set the stop-loss · close all ${fmtWhen(S.exit)}</div>` : ""}
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
          ${book.length ? `<button type="button" class="ghost" id="wkOpenBookBtn">${icon("bolt")}Open Book (${book.length}) + Stops</button>` : ""}
          ${matchedOpen.length ? `<button type="button" class="ghost" id="wkCloseBookBtn">Close Open Book (${matchedOpen.length})</button>` : ""}
          <button class="scan" id="wkCheck">Check weekend moves</button>
        </div>
      </div>
      <div class="wk-note warn-t" id="wkError" aria-live="polite"></div>
      ${preview && book.length ? `<div class="wk-note">Preview only. Re-check after ${fmtWhen(S.window_open)}.</div>` : ""}
      ${sameSide ? `<div class="wk-note warn-t">${book.filter((r) => r.signal === book[0].signal).length} of ${book.length} are ${book[0].signal}s on stocks that moved together: expect them to win or lose together.</div>` : ""}
      <div class="wk-tickets">
        ${book.map((r) => wkTicket(r, S, preview, derivLookup)).join("")}
      </div>
    </section>

    <section class="wk-rest">
      <h2>All stock and index perps</h2>
      <table class="kv">
        <tr><th>Contract</th><th class="num">Friday close</th><th class="num">Now</th><th class="num">Move</th><th>Status</th></tr>
        ${L.rows.map((r) => {
          const held = derivLookup[r.symbol];
          const heldBadge = held ? ` <span class="held-tag ${held.side}">HELD ${held.side.toUpperCase()} (${fmtSignedEur(held.unrealized_pnl_eur)})</span>` : "";
          return `<tr class="${r.in_book ? "" : "dim"}"><td><b>${esc(r.display)}</b> <span class="muted">${esc(r.name || "")}</span>${heldBadge}</td>
          <td class="num">${r.fri_close ? fmtPx(r.fri_close) : "–"}</td><td class="num">${fmtPx(r.price)}</td>
          <td class="num ${r.move == null ? "" : r.move > 0 ? "up" : "down"}">${r.move == null ? "–" : fmtPct(r.move * 100, 2, true)}</td>
          <td>${r.in_book ? `<span class="side ${r.signal}">${r.signal.toUpperCase()}</span>` : `<span class="muted">${esc(r.reason || "")}</span>`}</td></tr>`;
        }).join("")}
      </table>
    </section>

    <section class="wk-two wk-one">
      <div>
        <h2>How it works</h2>
        <ul class="wk-rules">
          <li>Stock perps drift on thin crypto trading over the weekend, then snap back when Wall Street reopens.</li>
          <li>Moved more than 1% since Friday: fade it. Stop at 3× the move, no target, close 1h after Monday's open.</li>
          <li>Backtest: ${L.evidence.trades} trades, <b>+${L.evidence.net_per_trade_pct}%</b> per trade after costs, ${(L.evidence.green_rate * 100).toFixed(0)}% green, worst ${L.evidence.worst_pct}%.</li>
          <li class="warn-t">Mostly from Aug–Nov 2026; earlier months were break-even. Start small.</li>
        </ul>
      </div>
    </section>`;

  $("#wkOpenPfBtn")?.addEventListener("click", () => switchView("portfolio"));
  $$("[data-wk-pfjump]", el).forEach((btn) =>
    btn.addEventListener("click", () => {
      switchView("portfolio");
      jumpToPortfolioPosition(btn.dataset.wkPfjump, "derivatives");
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
  $("#wkCheck").addEventListener("click", async (e) => {
    e.target.classList.add("running");
    e.target.textContent = "Checking…";
    await renderWeekend(true).catch((err) => {
      e.target.classList.remove("running");
      e.target.textContent = "Check weekend moves";
      $("#wkError").textContent = `Check failed: ${err.message}`;
    });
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
  const back = p.notional_eur * Math.abs(r.move) - p.notional_eur * p.cost_pct / 100;
  const held = derivLookup[r.symbol];
  let krakenStrip = "";
  if (held) {
    const same = held.side === r.signal;
    krakenStrip = `<div class="wk-k-match ${same ? "same" : "conflict"}">
      <span>${same ? `${icon("check")} Already open on Kraken: <b>${held.side.toUpperCase()}</b> ${held.leverage}x · P&amp;L ${fmtSignedEur(held.unrealized_pnl_eur)}` : `${icon("warn")} Conflict: you hold <b>${held.side.toUpperCase()}</b> on Kraken (signal is ${r.signal.toUpperCase()})`}</span>
      <button type="button" class="mini-btn" data-wk-pfjump="${esc(r.symbol)}">Portfolio →</button>
    </div>`;
  }
  return `<div class="wk-ticket ${r.signal}">
    <div class="wk-t-head">
      <div><b>${esc(r.display)}</b> <span class="muted">${esc(r.name || "")}</span></div>
      <span class="side ${r.signal}">${r.signal.toUpperCase()}</span>
    </div>
    ${krakenStrip}
    <div class="wk-mkt">
      <div><div class="k">Since Friday</div><div class="v ${r.move > 0 ? "up" : "down"}">${fmtPct(r.move * 100, 2, true)}</div></div>
      <div><div class="k">Fri close</div><div class="v">${fmtPx(r.fri_close)}</div></div>
      <div><div class="k">Now</div><div class="v">${fmtPx(r.price)}</div></div>
    </div>
    <div class="wk-pos">
      <div class="wk-pos-h">Recommended position</div>
      <div class="terms wk-terms">
        <div><div class="k">Side · size</div><div class="v"><span class="${r.signal === "short" ? "down" : "up"}">${r.signal.toUpperCase()}</span> ${p.qty}</div></div>
        <div><div class="k">Margin</div><div class="v">${fmtEur(p.margin_eur)}</div></div>
        <div><div class="k">Leverage</div><div class="v">${p.leverage}x</div></div>
        <div><div class="k">Stop-loss</div><div class="v down">${fmtPx(p.stop)} <span class="muted wk-sub">${sg > 0 ? "−" : "+"}${p.stop_pct.toFixed(1)}%</span></div></div>
        <div><div class="k">Liquidation</div><div class="v muted">${fmtPx(p.liquidation)}</div></div>
        <div><div class="k">Position value</div><div class="v">${fmtEur(p.notional_eur, 0)}</div></div>
        <div><div class="k">Loss at stop</div><div class="v down">${fmtEur(p.max_loss_eur)}</div></div>
        <div><div class="k">Expected</div><div class="v ${cls(p.ev_eur)}">${fmtSignedEur(p.ev_eur)}</div></div>
        <div><div class="k" title="Profit if price returns to Friday's close">If it reverts</div><div class="v up">${fmtSignedEur(back)}</div></div>
      </div>
      <div class="tm-quick-bar">
        <button type="button" class="mini-btn act-primary" data-wk-qopen="${esc(r.symbol)}">${icon("bolt")}Quick Open ${r.signal.toUpperCase()} + Stop</button>
        <button type="button" class="mini-btn" data-wk-modal="${esc(r.symbol)}">Customize &amp; Chart →</button>
        ${held ? `<button type="button" class="mini-btn act-danger" data-wk-close="${esc(r.symbol)}">Close Position…</button>` : ""}
      </div>
    </div>
  </div>`;
}

// ---------- wiring ----------
function bind() {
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
  onOpenPortfolioPosition: (symbol, venue) => {
    switchView("portfolio");
    jumpToPortfolioPosition(symbol, venue);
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
  onInspectInCrash: async (symbol, mode) => {
    switchView("crash");
    await openCrashResearch(symbol, mode);
  },
  onRunCrashScan: async (mode) => {
    switchView("crash");
    await triggerCrashScanFromExternal(mode);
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
