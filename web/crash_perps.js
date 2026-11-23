// Remora Crash Dips · Perpetual Contracts Suite (vanilla ES module, zero build step).
import { icon } from "/static/icons.js";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const PERP_TIER_META = {
  strong_trade: { label: "Strong Trade", cls: "st" },
  tactical_trade: { label: "Tactical Trade", cls: "tt" },
  watch: { label: "Watch", cls: "wt" },
  no_edge: { label: "No Edge", cls: "ne" },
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

// ---------- 1. Macro & Perp Regime Header ----------
export function renderPerpMacroSection(ctx) {
  const { cstate, renderModeSwitchHtml, bindCommonModeSwitch, onStartPerpScan, onCancelScan, onRefreshMacro } = ctx;
  const el = $("#crashMacro");
  if (!el) return;
  const ps = cstate.perps;
  const m = ps.macro;
  const sm = ps.scan?.summary;
  const counts = sm?.counts || {};
  const cov = sm?.coverage || {};

  const futEq = cstate.portfolio?.derivatives?.connected ? cstate.portfolio.derivatives.account?.margin_equity_eur : null;
  const ctrlHtml = `<div class="crash-ctrl">
    <div class="chips" id="perpRiskChips" title="Kelly risk profile for perpetual position sizing">
      ${["conservative", "balanced", "growth"]
        .map((rp) => `<button type="button" data-rp="${rp}" class="${ps.riskProfile === rp ? "on" : ""}">${rp[0].toUpperCase() + rp.slice(1)}</button>`)
        .join("")}
    </div>
    <label class="cap-in" title="Total perpetual capital in EUR for margin & leverage sizing">
      <span>Perp €</span>
      <input type="number" id="perpCapInput" value="${esc(ps.capitalEur)}" min="25" step="50" />
    </label>
    ${futEq && futEq >= 10 ? `<button type="button" class="mini-btn" id="perpUseKrakenCap" data-kcap="${futEq}" title="Fill Perp budget from live Kraken Futures equity">Kraken ${fmtEur(futEq, 0)}</button>` : ""}
    <button class="ghost" id="perpRefreshMacro" title="Refresh live macro, VIX, Crypto F&amp;G &amp; funding">${icon("refresh")}Macro</button>
    <button class="scan ${cstate.running ? "running" : ""}" id="perpScanBtn"><span class="scan-label">${cstate.running ? "Scanning perps… (cancel)" : "Scan all perpetuals"}</span></button>
  </div>`;

  if (!m) {
    el.innerHTML = `<div class="crash-top">
      <div class="ctx-lead">
        <div class="phase-row">${renderModeSwitchHtml()}<span class="perp-badge">All Kraken Perpetuals · Long &amp; Short</span></div>
        <h1>Perpetual Contracts Crash Suite</h1>
        <p>Loading VIX, S&amp;P 500, Nasdaq 100, Crypto Fear &amp; Greed, and live Kraken Futures funding…</p>
      </div>
      ${ctrlHtml}
    </div>`;
    bindCommonModeSwitch();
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
  const sev = d.severity_score ?? 50;
  const sevCls = sev >= 70 ? "down" : sev >= 45 ? "warn-t" : "up";

  const scanSub = sm
    ? `Last scan: <b>${counts.longs || 0} Long</b> · <b>${counts.shorts || 0} Short</b> (${counts.strong_trade || 0} Strong, ${counts.tactical_trade || 0} Tactical) across <b>${cov.scanned || 0}</b> Kraken perpetuals in ${sm.duration_s}s.`
    : `Scans every perpetual contract listed on Kraken (~196 contracts across Crypto, Stocks/xStocks, Indices, Commodities &amp; FX).`;

  const groupsHtml = (m.perp_groups || [])
    .map((g) => {
      const r7 = g.med_7d_pct ?? 0;
      const bg = r7 <= -10 ? "hm-deep" : r7 <= -4 ? "hm-red" : r7 < 0 ? "hm-soft" : "hm-up";
      const active = ps.filters.group === g.group ? "active" : "";
      return `<button type="button" class="hm-tile ${bg} ${active}" data-pgroup="${esc(g.group)}" title="${esc(g.group)}: ${g.count} contracts (${g.recommended_count} recommended). Click to filter table.">
        <div class="hm-top"><b>${esc(g.group)}</b><span class="${cls(r7)}">${fmtPct(r7, 1, true)} 7d</span></div>
        <div class="hm-name">${g.count} perps · <b>${g.recommended_count} trades</b></div>
        <div class="hm-sub">24h ${fmtPct(g.med_24h_pct, 1, true)} · DD ${fmtPct(g.med_dd_pct, 1)}</div>
        <div class="hm-role">Med fund ${fmtPct(g.med_funding_8h_pct, 4, true)}/8h</div>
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
          <span class="phase-tag">${esc(reg.label || d.phase || "Live Regime")}</span>
          <span class="perp-badge">Perpetuals · ${esc((cstate.status?.settings?.region || "eu").toUpperCase())}</span>
        </div>
        <h1>${esc(reg.stance || d.stance || "Dual-Side Crash Perpetuals Selection")}</h1>
        <p>${scanSub} <span class="muted">Liq buffer ≥${reg.liq_buffer || 1.6}× stop · Breadth ${pulse.pct_green_24h ?? "–"}% green 24h · ${pulse.pct_negative_funding ?? "–"}% neg funding.</span></p>
      </div>
      ${ctrlHtml}
    </div>

    <div class="ctx-figs crash-figs">
      <div class="fig"><div class="k">S&amp;P 500 (SPY)</div><div class="v">${fmtPx(spy.price)}</div><div class="s"><span class="${cls(spy.ret_1w)}">${fmtPct(spy.ret_1w, 1, true)}</span> 1w · Perp 24h <span class="${cls(reg.live_spy_24h_pct)}">${fmtPct(reg.live_spy_24h_pct, 1, true)}</span></div></div>
      <div class="fig"><div class="k">Nasdaq 100 (QQQ)</div><div class="v">${fmtPx(qqq.price)}</div><div class="s"><span class="${cls(qqq.ret_1w)}">${fmtPct(qqq.ret_1w, 1, true)}</span> 1w · Perp 24h <span class="${cls(reg.live_qqq_24h_pct)}">${fmtPct(reg.live_qqq_24h_pct, 1, true)}</span></div></div>
      <div class="fig"><div class="k">Semis (SMH)</div><div class="v">${fmtPx(smh.price)}</div><div class="s"><span class="${cls(smh.ret_1w)}">${fmtPct(smh.ret_1w, 1, true)}</span> 1w · <span class="down">${fmtPct(smh.dd_from_peak, 1)}</span> off high</div></div>
      <div class="fig"><div class="k">Cboe VIX · 10Y</div><div class="v ${vix.close >= 30 ? "down" : vix.close >= 22 ? "warn-t" : "up"}">${fmtNum(vix.close, 2)}</div><div class="s">High ${fmtNum(vix.high, 2)} · 10Y ${tr.y10 != null ? tr.y10.toFixed(2) + "%" : "–"}</div></div>
      <div class="fig"><div class="k">Bitcoin Perp (BTC)</div><div class="v">${fmtPx(btcPulse.price)}</div><div class="s"><span class="${cls(btcPulse.chg_24h_pct)}">${fmtPct(btcPulse.chg_24h_pct, 1, true)}</span> 24h · Fund ${fmtPct(btcPulse.funding_8h_pct, 4, true)}/8h</div></div>
      <div class="fig"><div class="k">Crypto Fear &amp; Greed</div><div class="v ${fng.value <= 25 ? "down" : fng.value >= 70 ? "up" : "warn-t"}">${fng.value ?? "–"}</div><div class="s">${esc(fng.label || "–")} · 30d avg ${fmtNum(fng.avg_30d, 0)}</div></div>
      <div class="fig"><div class="k">Kraken Perps Skew</div><div class="v">${pulse.pct_negative_funding != null ? pulse.pct_negative_funding + "% neg" : "–"}</div><div class="s">Med fund ${fmtPct(pulse.median_funding_8h_pct, 4, true)}/8h · Vol ${fmtBigUsd(pulse.total_volume_24h_usd)}</div></div>
    </div>

    ${groupsHtml ? `<div class="hm-wrap">
      <div class="hm-head">
        <span>Kraken Perpetuals Cohort Dispersion (${(m.perp_groups || []).length} asset groups)</span>
        <span class="muted">Click any cohort to filter the perpetuals board below</span>
      </div>
      <div class="hm-grid">${groupsHtml}</div>
    </div>` : ""}

    <details class="crash-drivers">
      <summary>Crash Drivers, Liquidation Risk &amp; Macro Calendar (${(d.drivers || []).length} active drivers)</summary>
      <div class="drv-grid">${driversHtml}</div>
      ${eventsHtml ? `<div class="drv-cal"><b>Upcoming macro calendar:</b> <ul>${eventsHtml}</ul></div>` : ""}
    </details>
  `;
  bindCommonModeSwitch();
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
  $$(".hm-tile[data-pgroup]").forEach((t) =>
    t.addEventListener("click", () => {
      const grp = t.dataset.pgroup;
      ps.filters.group = ps.filters.group === grp ? null : grp;
      renderPerpMacroSection(ctx);
      renderPerpTable(ctx);
      $("#crashBoard")?.scrollIntoView({ behavior: "smooth", block: "start" });
    })
  );
}

// ---------- 2. Recommended Perpetuals Portfolio Book ----------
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
    el.innerHTML = `<div class="pf">
      <div><h2>Recommended Perpetual Positions</h2><div class="sub">Capital ${fmtEur(cap, 0)} · Budget ${fmtEur(pf.margin_budget_eur, 0)}</div></div>
      <div class="muted">No perpetual contracts cleared the positive-expectancy Actionable bar in this scan. Staying flat or reviewing Watch candidates in the table below avoids negative-EV trades.</div>
    </div>`;
    return;
  }

  const segs = pf.positions
    .map((p) => {
      const w = Math.max(4, (p.margin_eur / cap) * 100);
      return `<div class="seg ${p.side}" style="width:${w}%" data-pjump="${esc(p.symbol)}" title="${esc(p.display)} (${p.side.toUpperCase()}) · Margin ${fmtEur(p.margin_eur)} @ ${p.leverage}x · EV ${fmtSignedEur(p.est_return_eur)}">${esc(p.display)} <small>${p.side === "long" ? "L" : "S"} ${p.margin_eur.toFixed(0)}€·${p.leverage}x</small></div>`;
    })
    .join("");

  const cards = pf.positions
    .map((p) => {
      const tm = PERP_TIER_META[p.tier] || { label: p.tier, cls: "tt" };
      const held = derivHeldFor(ctx, p.symbol);
      const heldNote = held
        ? held.side === p.side
          ? `<span class="held-tag ${held.side}">ALREADY OPEN ${held.side.toUpperCase()}</span>`
          : `<span class="conflict-tag">${icon("warn")} CONFLICTS WITH YOUR OPEN ${held.side.toUpperCase()}</span>`
        : "";
      return `<article class="perp-card ${p.side}" data-pjump="${esc(p.symbol)}">
        <div class="perp-card-head">
          <div>
            <b>${esc(p.display)}</b> <span class="muted mini">${esc(p.symbol)}</span> ${heldNote}
            <div class="muted mini">${esc(p.name)} · ${esc(p.archetype)}</div>
          </div>
          <div style="display:flex;gap:5px;align-items:center">
            <span class="tier-pill ${tm.cls}">${esc(tm.label)}</span>
            ${sideBadgeHtml(p.side)}
          </div>
        </div>
        <div class="terms perp-card-terms">
          <div><div class="k">Best Margin</div><div class="v">${fmtEur(p.margin_eur)}</div></div>
          <div><div class="k">Best Leverage</div><div class="v">${p.leverage}x <small>${fmtEur(p.notional_eur, 0)}</small></div></div>
          <div><div class="k">Est. Return (EV)</div><div class="v ${cls(p.est_return_eur)}">${fmtSignedEur(p.est_return_eur)} <small>${fmtPct(p.expected_roi_pct, 1, true)}</small></div></div>
          <div><div class="k">Est. Gain (Target)</div><div class="v up">${fmtSignedEur(p.est_gain_eur)} <small>${fmtPct(p.roi_at_target_pct, 0, true)}</small></div></div>
          <div><div class="k">Est. Loss (Stop)</div><div class="v down">−${fmtEur(p.est_loss_eur)} <small>${p.loss_at_stop_pct_of_margin?.toFixed(0) ?? "–"}% mgn</small></div></div>
          <div><div class="k">P(Win) · R:R</div><div class="v">${(p.p_win * 100).toFixed(0)}% <small>${p.rr}:1 · ${p.expected_r >= 0 ? "+" : ""}${p.expected_r}R</small></div></div>
          <div><div class="k">Entry · Hold</div><div class="v">${fmtPx(p.entry)} <small>${p.max_hold_h}h</small></div></div>
          <div><div class="k">Stop · Liq</div><div class="v down">${fmtPx(p.stop)} <small>Liq ${fmtPx(p.liquidation)}</small></div></div>
          <div><div class="k">Target · Qty</div><div class="v up">${fmtPx(p.target)} <small>${p.qty}</small></div></div>
        </div>
        <div class="tm-quick-bar">
          <button type="button" class="mini-btn act-primary" data-pq-open="${esc(p.symbol)}" data-pq-side="${esc(p.side)}">${icon("bolt")}Quick Open ${p.side.toUpperCase()} + SL/TP</button>
          <button type="button" class="mini-btn" data-pmodal="${esc(p.symbol)}" data-pmode="open_perp" data-pside="${esc(p.side)}">Customize &amp; Chart →</button>
        </div>
      </article>`;
    })
    .join("");

  const warns = (pf.warnings || []).map((w) => `<div class="wk-note warn-t" style="margin-top:8px">${icon("warn")} ${esc(w)}</div>`).join("");
  const liveFree = cstate.portfolio?.derivatives?.connected ? cstate.portfolio.derivatives.account?.available_margin_eur : null;

  el.innerHTML = `<div class="pf perp-pf">
    <div class="pf-top">
      <div>
        <h2>Recommended Perpetual Positions (${pf.long_count}L / ${pf.short_count}S)</h2>
        <div class="sub">Correlation-guarded L/S book across ${fmtEur(cap, 0)} capital · Max 30% combined stop-loss cap · Avg ${pf.avg_leverage}x leverage</div>
      </div>
      <div>
        <div class="alloc">${segs}<div class="free">${fmtEur(pf.free_margin_eur)} free margin</div></div>
        <div class="pf-meta">
          <span>Margin Used <b>${fmtEur(pf.margin_used_eur)} / ${fmtEur(pf.margin_budget_eur, 0)}</b></span>
          ${liveFree != null ? `<span>Kraken Free Margin <b class="${liveFree < pf.margin_used_eur ? "warn-t" : "up"}">${fmtEur(liveFree)}</b></span>` : ""}
          <span>Net Exposure <b class="${cls(pf.net_exposure_eur)}">${fmtSignedEur(pf.net_exposure_eur, 0)}</b></span>
          <span>Combined Est. Gains <b class="up">${fmtSignedEur(pf.total_est_gain_eur)}</b></span>
          <span>Combined Est. Loss <b class="down">−${fmtEur(pf.total_est_loss_eur)}</b></span>
          <span>Portfolio Est. Return <b class="${cls(pf.total_ev_eur)}">${fmtSignedEur(pf.total_ev_eur)} (${fmtPct(pf.portfolio_expected_return_pct, 2, true)} cap · ${fmtPct(pf.margin_expected_roi_pct, 1, true)} mgn)</b></span>
          ${pf.skipped?.length ? `<span class="muted" title="${esc(pf.skipped.map((s) => `${s.display}: ${s.reason}`).join("\n"))}">${pf.skipped.length} correlation/budget capped</span>` : ""}
        </div>
        ${warns}
      </div>
    </div>
    <div class="perp-cards">${cards}</div>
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
}

function jumpToPerpRow(ctx, sym) {
  const ps = ctx.cstate.perps;
  ps.filters = { tier: "all", cls: "any", group: null, tradeableOnly: false, q: "" };
  const sIn = $("#perpTableSearch");
  if (sIn) sIn.value = "";
  $$('[data-pfilter="tier"] button').forEach((b) => b.classList.toggle("on", b.dataset.v === "all"));
  $$('[data-pfilter="cls"] button').forEach((b) => b.classList.toggle("on", b.dataset.v === "any"));
  ps.open.add(sym);
  renderPerpTable(ctx);
  document.querySelector(`#crashRows tr[data-psym="${sym}"]`)?.scrollIntoView({ behavior: "smooth", block: "start" });
}

// ---------- 3. Perpetuals Research Workbench ----------
export function renderPerpWorkbench(ctx) {
  const { cstate, runPerpResearch } = ctx;
  const el = $("#crashWorkbench");
  if (!el) return;
  const ps = cstate.perps;
  const r = ps.research;
  const quickBtns = QUICK_PERPS.map(
    (t) => `<button type="button" class="wb-quick" data-pqsym="${esc(t)}">${esc(t)}</button>`
  ).join("");

  let bodyHtml = "";
  if (ps.researchLoading) {
    bodyHtml = `<div class="wb-loading">Pulling Kraken 1d/4h/1h candles, live mark/funding/OI, cross-exchange Binance/Bybit/Hyperliquid positioning, Nasdaq fundamentals or CoinGecko/DeFiLlama data, and sizing LONG &amp; SHORT plans…</div>`;
  } else if (ps.researchError) {
    bodyHtml = `<div class="wb-err">${esc(ps.researchError)}</div>`;
  } else if (r) {
    bodyHtml = renderPerpDossierHtml(ctx, r);
  }

  el.innerHTML = `
    <div class="wb-bar">
      <div class="wb-title">
        <h2>Perpetual Contract Workbench</h2>
        <span class="muted">Inspect <b>any Kraken perpetual contract</b> (BTC, ETH, SOL, NVDAx, QQQx, XAU, WTIOIL, HYPE…) — full 7-pillar L/S scoring, cross-exchange funding &amp; OI, best leverage/margin, est. gain/loss/return &amp; 4H/1D charts.</span>
      </div>
      <form class="wb-form" id="pwbForm">
        <input type="text" id="pwbInput" list="perpCatalogList" placeholder="Enter any perp or ticker (BTC, PF_XBTUSD, NVDAx, SOL, XAU, WTIOIL…)" value="${esc(r?.display || "")}" autocomplete="off" />
        <datalist id="perpCatalogList"></datalist>
        <button type="submit" class="wb-go">Analyze Perp</button>
      </form>
      <div class="wb-quicks"><span class="muted">Quick study:</span> ${quickBtns}</div>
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
    ["dislocation", "Crash Dislocation", "18%"],
    ["positioning", "Derivatives Positioning", "18%"],
    ["technical", "Multi-TF Technicals", "18%"],
    ["fundamentals", "Quality / Tokenomics", "16%"],
    ["empirical", "Empirical Backtest", "12%"],
    ["catalysts", "News & Catalysts", "10%"],
    ["execution", "Liquidity & Execution", "8%"],
  ];
  return `<div class="pillars">${items
    .map(([k, lbl, w]) => {
      const obj = p[k] || {};
      const v = typeof obj === "number" ? obj : obj.score ?? 0;
      const bias = typeof obj === "object" ? obj.bias ?? 0 : 0;
      const barCls = v >= 68 ? "up-bar" : v >= 45 ? "mid-bar" : "dn-bar";
      const dirTag = k === "execution"
        ? `<span class="p-dir muted">liq</span>`
        : bias >= 0.12
          ? `<span class="p-dir up">↑L</span>`
          : bias <= -0.12
            ? `<span class="p-dir down">↓S</span>`
            : `<span class="p-dir muted">·</span>`;
      return `<div class="p-row p-row-perp">
        <span class="p-lbl">${lbl} <small>${w}</small></span>
        ${dirTag}
        <span class="p-track"><i class="${barCls}" style="width:${Math.min(100, v)}%"></i></span>
        <span class="p-val">${Number(v).toFixed(0)}</span>
      </div>`;
    })
    .join("")}</div>`;
}

function renderLongVsShortTable(r) {
  const pl = (r.plans || {}).long;
  const ps = (r.plans || {}).short;
  if (!pl && !ps) return "";
  const row = (sd, p) => {
    if (!p) return "";
    const isBest = r.best_side === sd;
    return `<tr class="${isBest ? "ls-best" : "dim"}">
      <td>${sideBadgeHtml(sd)} ${isBest ? `<small class="muted">${icon("star")} best</small>` : ""}</td>
      <td>${esc(p.strategy_label || p.strategy)}</td>
      <td class="num">${(p.p_win * 100).toFixed(0)}% / ${(p.p_green * 100).toFixed(0)}%</td>
      <td class="num">${fmtEur(p.margin_eur)} @ ${p.leverage}x</td>
      <td class="num up">${fmtSignedEur(p.profit_at_target_eur)}</td>
      <td class="num down">−${fmtEur(p.max_loss_eur)}</td>
      <td class="num ${cls(p.ev_eur)}"><b>${fmtSignedEur(p.ev_eur)}</b> <small>(${p.expected_r >= 0 ? "+" : ""}${p.expected_r}R)</small></td>
    </tr>`;
  };
  return `<div class="wb-card">
    <h4>LONG vs SHORT Dual-Side Evaluation</h4>
    <table class="kv ls-cmp">
      <tr><th>Side</th><th>Strategy</th><th class="num">P(Win)/Green</th><th class="num">Best Margin · Lev</th><th class="num">Est. Gain</th><th class="num">Est. Loss</th><th class="num">Est. Return</th></tr>
      ${row("long", pl)}
      ${row("short", ps)}
    </table>
  </div>`;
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
    return `<div class="wb-card"><p class="muted">${esc(r.tier_reason || "No perpetual plan available for this contract.")}</p></div>`;
  }
  const oppSide = side === "long" ? "short" : "long";
  const hasOpp = Boolean(plans[oppSide]);
  const sgn = side === "long" ? 1 : -1;
  const pLossPct = (p.p_loss * 100).toFixed(0);
  const pWinPct = (p.p_win * 100).toFixed(0);
  const pToPct = (p.p_timeout * 100).toFixed(0);

  return `<div class="ticket">
    <div class="wb-card">
      <div class="tk-head">
        <h4>${sideBadgeHtml(side)} Recommended Order Ticket · ${esc(p.strategy_label || "")}</h4>
        ${hasOpp ? `<button type="button" class="mini-btn" data-toggle-side="${esc(r.symbol)}" data-next-side="${oppSide}">View ${oppSide.toUpperCase()} plan</button>` : ""}
      </div>
      <div class="ladder">
        <span class="lbl">Target (${p.rr}:1 R:R)</span><span class="px up">${fmtPx(p.target)}</span><span class="pct up">+${p.target_pct.toFixed(2)}%</span>
        <span class="lbl">Entry (Mark/Mid)</span><span class="px">${fmtPx(p.entry)}</span><span class="pct muted">max hold ${p.max_hold_h}h</span>
        <span class="lbl">Stop-Loss</span><span class="px down">${fmtPx(p.stop)}</span><span class="pct down">−${p.stop_pct.toFixed(2)}%</span>
        <span class="lbl">Liquidation (Isolated)</span><span class="px muted">${fmtPx(p.liquidation)}</span><span class="pct muted">${p.liq_pct.toFixed(1)}% (${p.liq_buffer_ratio}× stop)</span>
      </div>
    </div>
    <div class="terms">
      <div><div class="k">Est. Best Margin</div><div class="v">${fmtEur(p.margin_eur)} <small>${p.qty} qty</small></div></div>
      <div><div class="k">Est. Best Leverage</div><div class="v">${p.leverage}x <small>notional ${fmtEur(p.notional_eur, 0)}</small></div></div>
      <div><div class="k">Est. Return (EV)</div><div class="v ${cls(p.ev_eur)}">${fmtSignedEur(p.ev_eur)} <small>${fmtPct(p.expected_roi_pct, 1, true)} ROI</small></div></div>
      <div><div class="k">Est. Gains (at Target)</div><div class="v up">${fmtSignedEur(p.profit_at_target_eur)} <small>${fmtPct(p.roi_at_target_pct, 0, true)} mgn</small></div></div>
      <div><div class="k">Est. Loss (at Stop)</div><div class="v down">−${fmtEur(p.max_loss_eur)} <small>${p.risk_pct_of_capital}% cap</small></div></div>
      <div><div class="k">Expected R · Green %</div><div class="v ${cls(p.expected_r)}">${p.expected_r >= 0 ? "+" : ""}${p.expected_r}R <small>${(p.p_green * 100).toFixed(0)}% green</small></div></div>
    </div>
    <div class="probs">
      Outcomes: <b>${pWinPct}% target</b> · <b>${pToPct}% timeout</b> · <b>${pLossPct}% stop</b> (worst-case margin loss ${fmtEur(p.worst_case_loss_eur)})
      <div class="probbar"><i class="w" style="width:${pWinPct}%"></i><i class="t" style="width:${pToPct}%"></i><i class="l" style="width:${pLossPct}%"></i></div>
      <div class="probsrc">Costs ${p.cost_pct}% round-trip (fees + spread + funding ${fmtPct(p.funding_cost_pct, 3, true)}) · Calibrated P(win) ${((p.p_cal_win || 0) * 100).toFixed(0)}%, own/shrunk crash BT ${((p.p_emp_win || 0) * 100).toFixed(0)}%.</div>
    </div>
    ${r.inst?.region_ok !== false ? `<div class="tm-quick-bar">
      <button type="button" class="mini-btn act-primary" data-pq-open="${esc(r.symbol)}" data-pq-side="${esc(side)}">${icon("bolt")}Quick Open ${side.toUpperCase()} (${p.leverage}x) + SL/TP</button>
      <button type="button" class="mini-btn" data-pmodal="${esc(r.symbol)}" data-pmode="open_perp" data-pside="${esc(side)}">Customize Size / SL / TP &amp; Chart →</button>
    </div>` : ""}
  </div>`;
}

function renderPerpDossierHtml(ctx, r) {
  const { cstate } = ctx;
  const ps = cstate.perps;
  const cm = r.crash_metrics || {};
  const pos = r.pos || {};
  const tech = r.tech || {};
  const cat = r.catalysts || {};
  const nar = r.narrative || {};
  const inst = r.inst || {};
  const tm = PERP_TIER_META[r.tier] || { label: r.tier, cls: "ne" };
  const hasGemini = Boolean(cstate.status?.keys?.gemini);
  const inCmp = ps.compare.some((x) => x.symbol === r.symbol);
  const activeSide = ps.sideView[r.symbol] || (r.recommended_side && r.recommended_side !== "none" ? r.recommended_side : r.best_side);
  const p = (r.plans || {})[activeSide] || r.recommended_plan || {};
  const held = derivHeldFor(ctx, r.symbol);
  const conflictBanner = held && r.recommended_side && r.recommended_side !== "none" && r.recommended_side !== held.side
    ? ` <span class="conflict-tag">${icon("warn")} OPPOSES YOUR ${held.side.toUpperCase()}</span>`
    : "";
  const heldBanner = held
    ? `<div class="my-pos-banner">
        <div>
          <b>Your Open Kraken Perpetual</b> · <span class="side ${held.side}">${held.side.toUpperCase()}</span> ${held.leverage}x · Size ${held.size} (${fmtEur(held.notional_eur, 0)})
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

  return `<div class="wb-dossier">
    ${heldBanner}
    <div class="wb-dhead">
      <div>
        <div class="wb-id">
          <span class="wb-sym">${esc(r.display)}</span>
          <span class="wb-name">${esc(r.name)} (${esc(r.symbol)})</span>
          ${sideBadgeHtml(r.recommended_side, r.recommended_side === "none" ? `NO EDGE (lean ${r.best_side?.toUpperCase()})` : r.recommended_side.toUpperCase())}
          <span class="tier-pill ${tm.cls}">${esc(tm.label)}</span>
          <span class="arch-pill">${esc(r.archetype)}</span>
          ${!inst.region_ok ? `<span class="restricted">Not tradeable in region</span>` : ""}
        </div>
        <div class="wb-sub">
          ${esc(r.group)} · ${esc(inst.category)} · Max Kraken Lev <b>${inst.max_leverage}x</b> · Maint Margin <b>${((inst.maint_margin || 0.05) * 100).toFixed(1)}%</b>
          · 24h Vol <b>${fmtBigUsd(r.tk?.volume_usd)}</b> · Spread <b>${((r.tk?.spread_frac || 0) * 100).toFixed(3)}%</b>
          ${r.from_cache ? ` · <span class="muted">cached</span>` : ""}
        </div>
      </div>
      <div class="wb-dactions">
        <div class="wb-score-box">
          <div class="k">Conviction</div>
          <div class="v">${r.score}<span>/100</span></div>
        </div>
        <button class="ghost" id="pwbCmpBtn">${inCmp ? `${icon("check")}Comparing` : "+ Compare"}</button>
        <button class="ghost" id="pwbRefreshBtn">${icon("refresh")}Refresh</button>
        ${hasGemini ? `<button class="ghost" id="pwbAiBtn">${icon("spark")}AI Web Deep-Dive</button>` : ""}
        <button class="ghost" id="pwbCloseBtn" title="Close dossier">${icon("close")}</button>
      </div>
    </div>

    <div class="wb-kpis">
      <div><div class="k">Mark / Mid Price</div><div class="v">${fmtPx(cm.price)}</div><div class="s ${cls(cm.ret_24h)}">${fmtPct(cm.ret_24h, 2, true)} 24h</div></div>
      <div><div class="k">7d · 30d Move</div><div class="v ${cls(cm.ret_7d)}">${fmtPct(cm.ret_7d, 1, true)}</div><div class="s">30d ${fmtPct(cm.ret_30d, 1, true)} · vs Bench ${fmtPct(cm.rel_7d_bench, 1, true)}</div></div>
      <div><div class="k">Peak DD · 7d Bounce</div><div class="v down">${fmtPct(cm.dd_from_peak, 1)}</div><div class="s">Off 7d low <span class="up">${fmtPct(cm.rebound_from_low_7d_pct, 1, true)}</span></div></div>
      <div><div class="k">Funding (Kraken / Cross)</div><div class="v ${cls(-(pos.kraken_funding_8h_pct || 0))}">${fmtPct(pos.kraken_funding_8h_pct, 4, true)}/8h</div><div class="s">APR ${fmtPct(pos.kraken_funding_apr_pct, 1, true)} · Cross ${fmtPct(pos.cross_funding_8h_pct, 4, true)}</div></div>
      <div><div class="k">Total OI · 24h OI Δ</div><div class="v">${fmtBigUsd(pos.oi_usd_total || pos.oi_usd_kraken)}</div><div class="s">24h OI ${fmtPct(pos.oi_change_24h_pct, 1, true)} · L/S ${fmtNum(pos.ls_ratio_accounts, 2)}</div></div>
      <div><div class="k">RSI (4h / 1d) · Vol</div><div class="v">${fmtNum(cm.rsi_4h, 1)} / ${fmtNum(cm.rsi_1d, 1)}</div><div class="s">AnnVol ${fmtPct(cm.ann_vol_30d, 0)} · ATR4h ${fmtPct(cm.atr_4h_pct, 2)}</div></div>
      <div><div class="k">Best Margin · Leverage</div><div class="v">${fmtEur(p.margin_eur)} @ ${p.leverage ?? "–"}x</div><div class="s">Gain <span class="up">${fmtSignedEur(p.profit_at_target_eur)}</span> · Loss <span class="down">−${fmtEur(p.max_loss_eur)}</span></div></div>
      <div><div class="k">Est. Return (EV)</div><div class="v ${cls(p.ev_eur)}">${fmtSignedEur(p.ev_eur)}</div><div class="s">${fmtPct(p.expected_roi_pct, 1, true)} ROI · ${p.expected_r >= 0 ? "+" : ""}${p.expected_r ?? "–"}R</div></div>
    </div>

    <div class="wb-main-grid">
      <div class="wb-left">
        <div class="wb-card">
          <h4>7-Pillar Crash Perpetual Score</h4>
          ${renderPerpPillarBars(r.pillars)}
        </div>
        ${renderLongVsShortTable(r)}
        <div class="wb-card">
          <h4>${esc(nar.headline || "Quantitative Derivatives Thesis")}</h4>
          <p class="wb-thesis">${esc(nar.thesis || "")}</p>
          ${nar.entry_strategy ? `<div class="why"><b>Execution Plan:</b> ${esc(nar.entry_strategy)}</div>` : ""}
          ${(cat.red_flags || []).length ? `<div class="flags">${cat.red_flags.map((rf) => `<span title="${esc(rf.detail)}">${icon("warn")} ${esc(rf.label)}</span>`).join("")}</div>` : ""}
          ${(cat.bull_cues || []).length ? `<div class="flags bull-flags">${cat.bull_cues.map((bc) => `<span title="${esc(bc.detail)}">${icon("check")} ${esc(bc.label)}</span>`).join("")}</div>` : ""}
          <div class="cases">
            <div class="bull"><h4>Bullish / Long drivers</h4><ul>${(nar.bull_points || []).map((x) => `<li>${esc(x)}</li>`).join("") || "<li class='muted'>None flagged</li>"}</ul></div>
            <div class="bear"><h4>Bearish / Short &amp; risk drivers</h4><ul>${(nar.bear_points || []).map((x) => `<li>${esc(x)}</li>`).join("") || "<li class='muted'>None flagged</li>"}</ul></div>
          </div>
          ${r.deep_web ? `<div class="deep"><h4>Live Web Deep-Dive (${esc(r.deep_web.verdict || r.deep_web.structural_risk || "checked")})</h4><p>${esc(r.deep_web.summary || r.deep_web.dip_verdict || "")}</p>${(r.deep_web.fresh_catalysts || r.deep_web.fresh_findings || []).length ? `<ul>${(r.deep_web.fresh_catalysts || r.deep_web.fresh_findings).map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}${(r.deep_web.sources || []).length ? `<div class="src">Sources: ${r.deep_web.sources.slice(0, 5).map((u) => `<a href="${esc(u.url)}" target="_blank" rel="noopener">${esc(u.title || "source")}</a>`).join(" · ")}</div>` : ""}</div>` : ""}
        </div>
      </div>
      <div class="wb-right">
        <div id="pwbTicketSlot">${renderPerpTicketHtml(r, activeSide)}</div>
        <div class="chart wb-chart">
          <div class="chart-head">
            <span class="muted mini">${esc(r.display)} Perp · <span style="color:#6ea8fe">SMA20</span> · <span style="color:#f0b429">SMA50</span> · <span style="color:#c084fc">SMA200</span></span>
            <div class="chips" id="pwbTfChips">
              ${["4h", "1d"].map((tf) => `<button type="button" data-ptf="${tf}" class="${ps.researchChartTf === tf ? "on" : ""}">${tf.toUpperCase()}</button>`).join("")}
            </div>
          </div>
          <svg id="pwbChart_${esc(r.symbol)}"></svg>
        </div>
      </div>
    </div>

    <div class="tabs wb-tabs" id="pwbTabs">
      <div class="tabbar">
        ${[
          ["derivs", "Derivatives & Positioning"],
          ["tech", "Technicals & Crash Backtest"],
          ["fund", "Fundamentals / Tokenomics"],
          ["news", `News (${(r.news || []).length})`],
          ["specs", "Kraken Contract Specs"],
        ]
          .map(([k, lbl]) => `<button type="button" data-pwbtab="${k}" class="${ps.researchTab === k ? "on" : ""}">${lbl}</button>`)
          .join("")}
      </div>
      <div class="tabpane" id="pwbTabPane">${renderPerpWorkbenchTab(r, ps.researchTab)}</div>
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
  $$("#pwbTabs .tabbar button").forEach((b) =>
    b.addEventListener("click", () => {
      ps.researchTab = b.dataset.pwbtab;
      $$("#pwbTabs .tabbar button").forEach((x) => x.classList.toggle("on", x === b));
      $("#pwbTabPane").innerHTML = renderPerpWorkbenchTab(r, ps.researchTab);
    })
  );
  $("#pwbTicketSlot")?.addEventListener("click", (e) => {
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
    const btn = e.target.closest("[data-toggle-side]");
    if (!btn) return;
    ps.sideView[r.symbol] = btn.dataset.nextSide;
    $("#pwbTicketSlot").innerHTML = renderPerpTicketHtml(r, ps.sideView[r.symbol]);
    drawPerpChart(`pwbChart_${r.symbol}`, r, ps.researchChartTf, ps.sideView[r.symbol]);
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
        <tr><th>Cross-Exchange Funding &amp; OI</th><th class="num">Value</th></tr>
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
          <tr><td class="muted">Spot Dip Score (Quality / Val)</td><td class="num">${eqSc.score ?? "–"}/100 (${eqSc.pillars?.quality ?? "–"} / ${eqSc.pillars?.valuation ?? "–"})</td></tr>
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
    ["Position · Tier", (r) => `${sideBadgeHtml(r.recommended_side)} <span class="tier-pill ${(PERP_TIER_META[r.tier] || {}).cls || ""}">${esc((PERP_TIER_META[r.tier] || {}).label || r.tier)}</span> <b>${r.score}</b>`],
    ["Price · 24h · 7d", (r) => `${fmtPx(r.crash_metrics?.price)} · <span class="${cls(r.crash_metrics?.ret_24h)}">${fmtPct(r.crash_metrics?.ret_24h, 1, true)}</span> · <span class="${cls(r.crash_metrics?.ret_7d)}">${fmtPct(r.crash_metrics?.ret_7d, 1, true)}</span>`],
    ["Peak DD · 4h RSI", (r) => `<span class="down">${fmtPct(r.crash_metrics?.dd_from_peak, 1)}</span> · RSI ${fmtNum(r.crash_metrics?.rsi_4h, 1)}`],
    ["Kraken Fund 8h · OI", (r) => `${fmtPct(r.pos?.kraken_funding_8h_pct, 4, true)} · ${fmtBigUsd(r.pos?.oi_usd_total || r.pos?.oi_usd_kraken)}`],
    ["Best Margin · Leverage", (r) => r.recommended_plan ? `${fmtEur(r.recommended_plan.margin_eur)} @ <b>${r.recommended_plan.leverage}x</b>` : "–"],
    ["Est. Gain (Target)", (r) => r.recommended_plan ? `<span class="up">${fmtSignedEur(r.recommended_plan.profit_at_target_eur)}</span> (${fmtPct(r.recommended_plan.roi_at_target_pct, 0, true)})` : "–"],
    ["Est. Loss (Stop)", (r) => r.recommended_plan ? `<span class="down">−${fmtEur(r.recommended_plan.max_loss_eur)}</span> (${r.recommended_plan.risk_pct_of_capital}% cap)` : "–"],
    ["Est. Return (EV)", (r) => r.recommended_plan ? `<b class="${cls(r.recommended_plan.ev_eur)}">${fmtSignedEur(r.recommended_plan.ev_eur)}</b> (${r.recommended_plan.expected_r >= 0 ? "+" : ""}${r.recommended_plan.expected_r}R)` : "–"],
    ["P(Win) · R:R · Liq", (r) => r.recommended_plan ? `${(r.recommended_plan.p_win * 100).toFixed(0)}% · ${r.recommended_plan.rr}:1 · ${fmtPx(r.recommended_plan.liquidation)}` : "–"],
  ];

  el.innerHTML = `<div class="cmp-head">
      <h3>Perpetual Comparison (${cols.length}/3)</h3>
      <button type="button" class="ghost" id="pcmpClear">Clear</button>
    </div>
    <div class="table-wrap"><table class="kv cmp-tbl">
      <tr><th>Metric</th>${cols.map((r) => `<th class="num"><b>${esc(r.display)}</b> <small class="muted">${esc(r.symbol)}</small> <button type="button" class="cmp-x" data-prm="${esc(r.symbol)}" title="Remove">×</button></th>`).join("")}</tr>
      ${metricRows.map(([lbl, fn]) => `<tr><td class="muted">${lbl}</td>${cols.map((r) => `<td class="num">${fn(r)}</td>`).join("")}</tr>`).join("")}
    </table></div>`;
  $("#pcmpClear").addEventListener("click", () => {
    ctx.cstate.perps.compare = [];
    renderPerpCompareTray(ctx);
    renderPerpWorkbench(ctx);
  });
  $$(".cmp-x", el).forEach((b) =>
    b.addEventListener("click", () => {
      ctx.cstate.perps.compare = ctx.cstate.perps.compare.filter((x) => x.symbol !== b.dataset.prm);
      renderPerpCompareTray(ctx);
      renderPerpWorkbench(ctx);
    })
  );
}

// ---------- 5. Full-Universe Kraken Perpetuals Board ----------
export function mountPerpBoard(ctx) {
  const board = $("#crashBoard");
  if (!board) return;
  const ps = ctx.cstate.perps;
  board.innerHTML = `
    <div class="filters" id="perpFilters">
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
        <button data-v="stocks" class="${ps.filters.cls === "stocks" ? "on" : ""}">Stocks &amp; Index</button>
        <button data-v="crypto" class="${ps.filters.cls === "crypto" ? "on" : ""}">Crypto</button>
        <button data-v="commodities" class="${ps.filters.cls === "commodities" ? "on" : ""}">Commodities</button>
        <button data-v="fx_pre" class="${ps.filters.cls === "fx_pre" ? "on" : ""}">FX &amp; Pre-IPO</button>
      </div>
      <span class="sector-pill" id="perpGroupPill" hidden></span>
      <input type="search" id="perpTableSearch" placeholder="Filter all ~196 perpetuals…" value="${esc(ps.filters.q)}" autocomplete="off" />
      <div class="count" id="crashCount"></div>
    </div>
    <div class="table-wrap">
      <table class="grid perp-grid" id="perpGrid">
        <thead>
          <tr>
            <th data-psort="rank" class="num">#</th>
            <th data-psort="display">Contract</th>
            <th data-psort="side">Position</th>
            <th data-psort="score" class="num">Conviction</th>
            <th data-psort="r7d" class="num">7d · Peak DD</th>
            <th data-psort="funding" class="num">24h · Fund 8h</th>
            <th data-psort="pwin" class="num">P(Win) · R:R</th>
            <th data-psort="margin" class="num">Best Margin</th>
            <th data-psort="lev" class="num">Best Lev</th>
            <th data-psort="gain" class="num">Est. Gain</th>
            <th data-psort="loss" class="num">Est. Loss</th>
            <th data-psort="ev" class="num">Est. Return</th>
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
    case "r7d": return r.crash_metrics?.ret_7d;
    case "funding": return r.pos?.kraken_funding_8h_pct;
    case "pwin": return p.p_win;
    case "margin": return p.margin_eur;
    case "lev": return p.leverage;
    case "gain": return p.profit_at_target_eur;
    case "loss": return p.max_loss_eur;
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
  const sideHtml =
    r.recommended_side !== "none"
      ? `${sideBadgeHtml(r.recommended_side)} <span class="tier-pill ${tm.cls}">${esc(tm.label)}</span>`
      : `<span class="tier-pill ${tm.cls}">${esc(tm.label)}</span>${r.best_side && r.best_side !== "none" ? ` <small class="muted">(${r.best_side})</small>` : ""}`;
  const held = derivHeldFor(ctx, r.symbol);
  const heldTag = held
    ? `<span class="held-tag ${held.side}">OPEN ${held.side.toUpperCase()} ${fmtSignedEur(held.unrealized_pnl_eur)}</span>` +
      (r.recommended_side !== "none" && r.recommended_side !== held.side ? `<span class="conflict-tag">${icon("warn")} OPPOSES</span>` : "")
    : "";

  return `<tr class="row ${dim ? "dim" : ""} ${isOpen ? "open" : ""}" data-psym="${esc(r.symbol)}" tabindex="0" aria-expanded="${isOpen}">
    <td class="rank num">${r.rank ?? ""}</td>
    <td>
      <div class="tk">
        <b>${esc(r.display)} <span class="muted mini">${esc(r.symbol)}</span>${!r.inst?.region_ok ? `<span class="restricted">region</span>` : ""}${heldTag}${flagged}</b>
        <span>${esc(r.name)} · ${esc(r.archetype)}</span>
      </div>
    </td>
    <td>${sideHtml}</td>
    <td class="num"><span class="score"><span class="b"><i style="width:${r.score || 0}%"></i></span>${r.score ?? 0}</span></td>
    <td class="num"><span class="${cls(cm.ret_7d)}">${fmtPct(cm.ret_7d, 1, true)}</span><span class="exp-pct down">${fmtPct(cm.dd_from_peak, 1)} DD</span></td>
    <td class="num"><span class="${cls(cm.ret_24h)}">${fmtPct(cm.ret_24h, 1, true)}</span><span class="exp-pct">${fmtPct(pos.kraken_funding_8h_pct, 4, true)}</span></td>
    <td class="num">${p.p_win != null ? `${(p.p_win * 100).toFixed(0)}%` : "–"}<span class="exp-pct">${p.rr ? `${p.rr}:1 · ${p.expected_r >= 0 ? "+" : ""}${p.expected_r}R` : "–"}</span></td>
    <td class="num">${p.margin_eur != null ? fmtEur(p.margin_eur) : "–"}</td>
    <td class="num">${p.leverage != null ? `${p.leverage}x` : "–"}</td>
    <td class="num up">${p.profit_at_target_eur != null ? fmtSignedEur(p.profit_at_target_eur) : "–"}<span class="exp-pct">${p.roi_at_target_pct != null ? fmtPct(p.roi_at_target_pct, 0, true) : ""}</span></td>
    <td class="num down">${p.max_loss_eur != null ? `−${fmtEur(p.max_loss_eur)}` : "–"}<span class="exp-pct">${p.risk_pct_of_capital != null ? `${p.risk_pct_of_capital}% cap` : ""}</span></td>
    <td class="num ${cls(p.ev_eur)}"><b>${p.ev_eur != null ? fmtSignedEur(p.ev_eur) : "–"}</b><span class="exp-pct">${p.expected_roi_pct != null ? fmtPct(p.expected_roi_pct, 1, true) : ""}</span></td>
    <td class="num row-acts">
      <button type="button" class="mini-btn" data-pact="research" data-sym="${esc(r.symbol)}">Analyze</button>
      <button type="button" class="mini-btn" data-pmodal="${esc(r.symbol)}" data-pmode="open_perp">Trade</button>
      <button type="button" class="mini-btn" data-pact="cmp" data-sym="${esc(r.symbol)}">+Cmp</button>
    </td>
  </tr>
  <tr class="detail" data-pfor="${esc(r.symbol)}"><td colspan="13"><div class="expander ${isOpen ? "open" : ""}"><div>${isOpen ? perpDetailHtml(ctx, r) : ""}</div></div></td></tr>`;
}

function perpDetailHtml(ctx, r) {
  const nar = r.narrative || {};
  const cat = r.catalysts || {};
  const side = ctx.cstate.perps.sideView[r.symbol] || (r.recommended_side && r.recommended_side !== "none" ? r.recommended_side : r.best_side);
  return `<div class="panel">
    <div class="verdict">
      <h3>${esc(nar.headline || r.name)}</h3>
      <p class="thesis">${esc(nar.thesis || "")}</p>
      ${renderPerpPillarBars(r.pillars)}
      ${(cat.red_flags || []).length ? `<div class="flags" style="margin-top:10px">${cat.red_flags.map((rf) => `<span title="${esc(rf.detail)}">${icon("warn")} ${esc(rf.label)}</span>`).join("")}</div>` : ""}
      ${renderLongVsShortTable(r)}
      <div class="cases" style="margin-top:12px">
        <div class="bull"><h4>Bullish / Long drivers</h4><ul>${(nar.bull_points || []).map((x) => `<li>${esc(x)}</li>`).join("") || "<li class='muted'>None</li>"}</ul></div>
        <div class="bear"><h4>Bearish / Risk drivers</h4><ul>${(nar.bear_points || []).map((x) => `<li>${esc(x)}</li>`).join("") || "<li class='muted'>None</li>"}</ul></div>
      </div>
      <div style="display:flex;gap:8px;margin-top:8px">
        <button type="button" class="ghost" data-pact="research" data-sym="${esc(r.symbol)}">Open full dossier in Workbench →</button>
        <button type="button" class="ghost" data-pact="cmp" data-sym="${esc(r.symbol)}">+ Compare</button>
      </div>
    </div>
    <div>
      <div class="row-ticket-slot" data-rticket="${esc(r.symbol)}">${renderPerpTicketHtml(r, side)}</div>
      <div class="chart" style="margin-top:10px">
        <div class="chart-head"><span class="muted mini">${esc(r.display)} 4H · SMA20/50/200 + Entry / Target / Stop / Liq</span></div>
        <svg id="prowChart_${esc(r.symbol)}"></svg>
      </div>
    </div>
  </div>`;
}

export function renderPerpTable(ctx) {
  const ps = ctx.cstate.perps;
  const rows = filteredPerpRows(ctx);
  const tbody = $("#crashRows");
  if (!tbody) return;
  tbody.innerHTML = rows.map((r) => perpRowHtml(ctx, r)).join("");
  $("#crashCount").textContent = ps.rows.length ? `${rows.length} of ${ps.rows.length} perpetuals` : "";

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
    empty.innerHTML = `<h2>No Kraken perpetuals scan yet</h2><p>Click <b>Scan all perpetuals</b> above to run the full 8-stage crash suite across every perpetual contract listed on Kraken (~196 contracts: Crypto, xStocks, Indices, Commodities &amp; FX). You can also enter any perpetual symbol in the <b>Perpetual Contract Workbench</b> above right now.</p>`;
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
    th.addEventListener("click", () => {
      const k = th.dataset.psort;
      ps.sort = {
        key: k,
        asc: ps.sort.key === k ? !ps.sort.asc : ["rank", "display", "side", "loss"].includes(k),
      };
      renderPerpTable(ctx);
    })
  );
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
        const slot = document.querySelector(`.row-ticket-slot[data-rticket="${sym}"]`);
        if (slot) slot.innerHTML = renderPerpTicketHtml(r, ps.sideView[sym]);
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
        if (rec) togglePerpCompare(ctx, rec);
      }
      return;
    }
    const tr = e.target.closest("tr.row");
    if (tr && !e.target.closest("a")) togglePerpRow(ctx, tr.dataset.psym);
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

// ---------- 6. SVG Candlestick Chart with Entry/Target/Stop/Liquidation ----------
export function drawPerpChart(svgId, rec, tf = "4h", sideOverride = null) {
  const svg = document.getElementById(svgId);
  if (!svg) return;
  const full = tf === "1d" ? (rec.chart_1d || []) : (rec.chart_4h || rec.chart_1d || []);
  const W = Math.max(320, Math.round(svg.clientWidth || 580));
  const H = Math.round(svg.clientHeight || 240);
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  if (!full.length) {
    svg.innerHTML = `<text x="${W / 2}" y="${H / 2}" fill="currentColor" text-anchor="middle" opacity=".5" font-size="12">No candle history</text>`;
    return;
  }
  const data = full.slice(-110);
  const side = sideOverride || (rec.recommended_side && rec.recommended_side !== "none" ? rec.recommended_side : rec.best_side);
  const p = (rec.plans || {})[side] || rec.recommended_plan || {};
  const padR = 96, padT = 10, padB = 22, plotW = W - padR;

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
  const y = (v) => padT + (1 - (v - lo) / (hi - lo)) * (H - padT - padB);
  const n = data.length;
  const cw = plotW / n;

  const css = getComputedStyle(document.documentElement);
  const gv = (k) => css.getPropertyValue(k).trim();
  const up = gv("--up"), down = gv("--down"), faint = gv("--faint"), mute = gv("--mute"), grid = gv("--line-soft"), ink = gv("--bg");

  let g = "";
  const step = niceStep((hi - lo) / 5);
  for (let t = Math.ceil(lo / step) * step; t <= hi; t += step) {
    g += `<line x1="0" x2="${plotW}" y1="${y(t)}" y2="${y(t)}" stroke="${grid}" stroke-width="1"/><text x="${plotW + 8}" y="${y(t) + 4}" fill="${faint}" font-size="11">${fmtPx(t)}</text>`;
  }

  const every = Math.max(1, Math.round(n / 6));
  for (let i = every; i < n; i += every) {
    const d = new Date(data[i][0] * 1000);
    const label = d.toLocaleDateString([], { month: "short", day: "numeric" });
    g += `<text x="${i * cw + cw / 2}" y="${H - 6}" fill="${faint}" font-size="10.5" text-anchor="middle">${label}</text>`;
  }

  data.forEach((d, i) => {
    const [, o, h, l, c] = d;
    const x = i * cw + cw / 2;
    const col = c >= o ? up : down;
    g += `<line x1="${x}" x2="${x}" y1="${y(h)}" y2="${y(l)}" stroke="${col}" stroke-width="1"/>`;
    const top = y(Math.max(o, c));
    const bh = Math.max(1, Math.abs(y(o) - y(c)));
    g += `<rect x="${x - cw * 0.34}" y="${top}" width="${Math.max(1, cw * 0.68)}" height="${bh}" fill="${col}"/>`;
  });

  for (const [idx, col] of [[7, "#6ea8fe"], [8, "#f0b429"], [9, "#c084fc"]]) {
    const pts = [];
    data.forEach((d, i) => {
      if (d[idx] != null && d[idx] >= lo && d[idx] <= hi) {
        pts.push(`${(i * cw + cw / 2).toFixed(1)},${y(d[idx]).toFixed(1)}`);
      }
    });
    if (pts.length > 2) g += `<polyline fill="none" stroke="${col}" stroke-width="1.2" opacity="0.85" points="${pts.join(" ")}"/>`;
  }

  const lvls = [
    [p.target, up, "Tgt", "4 3", ink],
    [held?.entry_price, "#f59e0b", "MyEnt", "2 3", ink],
    [p.entry, mute, "Ent", "2 3", ink],
    [p.stop, down, "Stp", "4 3", ink],
    [p.liquidation, "#f59e0b", "Liq", "2 2", ink],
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

export function renderAllPerps(ctx) {
  renderPerpMacroSection(ctx);
  renderPerpWorkbench(ctx);
  renderPerpCompareTray(ctx);
  renderPerpPortfolio(ctx);
  renderPerpTable(ctx);
  renderPerpFoot(ctx);
}
