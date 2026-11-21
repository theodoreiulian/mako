# Backtest results: one year of replayed Remora scans

Revision 3 (weekend reversal) is at the top, then revision 2 (always return positions), then revision 1 (the review and loop).

Period: 2025-11-20 to 2026-11-14. Scans every 12h (718 scans) over all 208 Kraken perpetuals.
Account: the default settings (200 EUR, margin 20-140 EUR, leverage 2-10x).
Split: **train** 2025-11-20 to 2026-07-31 (variants were chosen here), **holdout** 2026-08-01
to 2026-11-14 (looked at only to check finalists).

Everything here can be reproduced with `python -m remora.backtest` (see the module docstring).

## Bottom line

1. **The original model loses money.** Replayed exactly as shipped (quant layer; no AI), it
   turned 200 EUR into 113 EUR (−43%) with an 87% peak-to-trough drawdown. It predicted a
   38% target-hit rate and +0.17R per trade; reality was 29% and +0.05R.
2. **No tested signal has a robust edge after costs.** Not the setups, not cross-sectional
   momentum, reversal, carry or low-volatility, not headline tone from any of the 21 news
   sources, not Bluesky volume, not new-listing shorts, and not Gemini. Effects that looked
   strong in train reversed or vanished in the holdout.
3. **So the return-maximising change is to stop paying for noise.** The calibrated model
   prices each plan by what plans like it actually realised (all negative this year), so
   it stops issuing Trade calls. Over the year it lost 16% (max drawdown 20%), all of it in
   the first six weeks while its calibration had under a month of data. It made no trades in
   the holdout, against −53% for the original.
4. **The 90%-correct target was not reached, and chasing it would cost money.** Details below.

## Revision 4: search for a weekday edge (target +20% a month)

Asked for: a weekday scanner whose suggested book returns +20% a month. Not reached; no change
shipped. For scale: +20% a month is a log growth of 2.19 a year, which needs an annualised
Sharpe of at least 2.1 at full Kelly (2.4 at half Kelly), sustained out of sample, after costs.

Tested on aligned 1h/15m/1d bars for all 208 perps, costs = 0.1% fees + quoted spread (median
alt 0.35% round trip), Nov–Jul vs Aug–Nov unless noted:

| Family | Result |
|---|---|
| Time-series momentum, 6h–14d lookbacks, 6h–7d holds | Negative after costs at short horizons; sign flips between periods at long ones. |
| Fade >10% 1h pumps / buy >10% 1–4h dumps (vs BTC) | +1.9% and +0.7% per trade entering on the extreme bar's close; 0 or negative with a 1h entry delay. On 15m bars the holdout edge is gone with a 15-minute reaction lag. It would need automated execution, and even then fills during pumps are worse than the quoted spread assumed. |
| Walk-forward LightGBM, 38 price/volume/funding features, monthly refit, 4h/24h/72h, raw and BTC-relative targets | Some settings positive Feb–Jul, ~0 or negative Aug–Nov; none positive in both with t > 1. |
| Resting limit orders 1–2.5 daily vols from price (maker fills) | Buys win in Aug–Nov and lose in Nov–Jul, sells the reverse: market beta, not liquidity premium. |
| Weeknight stock perps, entry 18:00–09:00 New York | Fading loses in Aug–Nov (t −4 to −6); following wins there but loses in Nov–Jul. |
| NYSE weekday-holiday closures (weekend logic) | 29 trades, mean ≈ 0. |
| News event types (listing, delisting, hack, unlock, ETF, burn, upgrade, SEC, partnership, airdrop), entry 1–2h after the item, return vs BTC | Only "short after hack" and "short after exchange listing" were negative in both periods over a week: −1.3%/−1.5% and −1.1%/−2.7% before ~0.35% costs, t ≈ 1–2, ~20 events a month. Everything else flips sign. |
| Hour-of-day seasonality on BTC/ETH/SOL/XRP | Train vs holdout hourly profile correlation −0.24 to −0.47. |
| Daily trend, sign of 20-day return, vol-targeted, 34 liquid alts, Nov 2024–Nov 2026 | +2.2%, +0.8%, +7.8% a month (Sharpe 0.8, 0.3, 2.9) at ~0.6x exposure. Only the 20-day lookback was positive in all three periods (10/50/100 were not), so the choice is post hoc. |

**Where the weekday losses come from.** The 20 EUR minimum margin at 2x minimum leverage puts every pick
at 40 EUR or more of exposure, so a pick meant to risk 0.5% of capital often risks 3–7% (wide stops on
volatile coins). The 20 picks with stops more than 25% wide made all of the weekday profit (+123 EUR,
June–August only). The other ~420 picks netted about −2 EUR, but with ±40 EUR monthly swings.
Weekday-only replays: current settings +70% (max DD −47%); 10 EUR/1x floor −10% (DD −29%);
2 positions −18% (DD −30%); both −17% (DD −19%). Skipping picks that risk more than 1.5/2/3% of
capital made the combined system −54/−50/−63%. Every way of cutting weekday risk also removed the
profit, because there is no edge underneath. No change shipped.

The best candidate (20-day trend) would need roughly 10–25x its tested exposure to reach +20% a
month in its two weaker periods, at which point a single bad month ends the account.

## Revision 3: weekend reversal on stock perps (current live model)

Searched for return sources with a structural reason to exist instead of more chart patterns:

| Idea | Result |
|---|---|
| Funding harvest (short perp + long spot) | Kraken funding is too low (BTC ~3% a year, most alts negative); spot + perp fees eat it. Not viable. |
| Weeknight reversal on stock perps | Fading overnight moves at the NYSE open loses (−0.1% to −0.6% per trade): by 09:15 New York the perp has already repriced. |
| **Weekend reversal on stock perps** | **Positive in both periods.** Kept. |
| FT coverage as a filter for the weekend trade | Moves without FT news reverted slightly more (+1.5% vs +1.0%), not significantly. Not used. |

**Weekend reversal.** The 29 stock/index perps trade 24/7 while NYSE is shut. Weekend prices are
set by thin, crypto-driven flow. When CME equity futures reopen (Sunday 18:00 New York) and NYSE
opens on Monday, prices re-anchor and much of the weekend move reverses, often past Friday's close.
Rule: move > 1% since Friday's close; enter Sunday between 12:00 UTC and 17:45 New York, fading it;
exit one hour after Monday's open; disaster stop at 3x the move; no take-profit (a take-profit at
Friday's close cut the gain to about zero, because the open usually overshoots).

Event study, entry Sunday 22:00 UTC, after 0.45% round-trip costs (double the usual spread):

| | Trades | Net per trade | Winners | t-stat | Worst |
|---|---|---|---|---|---|
| Nov–Jul | 85 | +0.25% | 47% | +0.7 | −9% |
| Aug–Nov | 108 | +2.29% | 64% | +4.3 | −11% |

21 of 26 contracts were positive; without the 3 best it still made +1.0% per trade (t = 3.2).

Live configuration replayed (weekend trades have their own capacity; weekday picks risk 0.5%):

| Period | Return | Max DD | Trades | Weekend P&L | Picks P&L |
|---|---|---|---|---|---|
| Train (Nov–Jul) | +38.9% | −46.6% | 350 | −0 EUR (37 trades) | +97 EUR |
| Holdout (Aug–Nov) | +104.0% | −6.2% | 208 | +246 EUR (84 trades) | +24 EUR |
| Full year | **+183%** | −46.6% | 558 | +246 EUR | +121 EUR |

Caveats, in order of importance:
- The weekend effect was found by looking at the whole year, and almost all of its profit is in
  Aug–Nov. In Nov–Jul it was break-even. It may be a feature of one regime.
- The weekday picks are still about break-even per trade; their P&L swings sign with small changes
  to how they are ranked (−80% to +37% across revisions). They are sized small for that reason.
- The displayed P(win) of a weekend trade means "closes green" (about 55%), not "hits the target":
  the target is a safety net that is rarely touched.
- Spreads on stock perps at weekends were not observed; the 0.45% cost test is the guard.

## Revision 2: always return the best positions

Requested change: a scan should never come back empty, and should aim for big winners.

What changed:
- **Picks.** When fewer than `max_positions` plans clear the Trade bar, the best remaining
  ones (tradeable on your platform, liquid, not a stablecoin) become "best pick" calls and
  fill the suggested book. They are ranked by expected R from `remora/ranker.json`, a
  4-feature model (stop width, liquidity, cross-sectional funding carry, crypto vs tradfi)
  built only on the effects that held in all 9 train months. In practice the carry term
  dominates: it prefers shorting contracts whose longs pay the most funding, and the reverse.
- **3:1 bracket for big winners.** Stop 2 ATR, target 6 ATR on 4h, up to 5 days.
- **Fixed-risk sizing for picks.** Each pick risks 1% of capital at the stop (the 20 EUR minimum
  margin can push it slightly higher). Trade calls keep fractional-Kelly sizing.

How it was chosen: 5 rankers x 7 exit rules, "take the top 4 every scan". None made money in
both periods. The chosen ranker was the only one close to break-even in both (train −0.03R,
holdout −0.02R per pick with this bracket). The 3:1 bracket produced the most 2R+ winners
(about 1 pick in 10) without being worse overall. Unlike revision 1, this choice was made after
seeing holdout results, so the holdout below is not a clean out-of-sample test.

Replay of the live configuration (walk-forward calibration and ranker refits):

| Period | Return | Max DD | Trades | Target hit | Any green | 2R+ winners | Avg R |
|---|---|---|---|---|---|---|---|
| Train (Nov–Jul) | +7.9% | −47.0% | 338 | 12% (pred 17%) | 37% | 13% | +0.01 |
| Holdout (Aug–Nov) | +26.8% | −16.2% | 128 | 10% (pred 16%) | 35% | 11% | −0.02 |
| Full year | **+36.8%** | −47.0% | 466 | 11% (pred 17%) | 36% | 12% | +0.00 |

Read this carefully: the average trade is break-even (0.00R, profit factor 1.08). The positive
year comes from a few large winners compounding, and it is fragile: a small change to the
hold-time estimate alone moved the full-year result from +44% to +37%. Expect long losing
streaks (64% of picks close red) paid for by occasional 3R wins. The displayed P(win) is
also optimistic by about 5 points for picks (16-17% predicted, 10-12% realised).

## Revision 1 results by variant

Equity simulations, compounding, positions held to exit, P&L booked only at exit.

| Variant | Train return | Train max DD | Holdout return | Holdout max DD |
|---|---|---|---|---|
| Original model | +20.9% | −87.4% | −53.1% | −74.1% |
| Drop 1h, breakout, momentum, news tilt | −15.6% | −83.1% | −12.3% | −67.1% |
| …plus funding-carry tilt | −80.8% | −90.2% | −52.3% | −64.0% |
| …plus ¼ Kelly, 3% max risk | +23.3% | −46.7% | −9.7% | −35.6% |
| Original, ¼ Kelly, 3% max risk | −0.4% | −41.4% | −10.7% | −51.9% |
| Robust filters + side-aware calibration + ¼ Kelly | **+47.1%** | −67.5% | **−12.7%** | −26.5% |
| Carry tilt + ¼ Kelly (one of the worst in train) | −37.6% | −65.4% | **+53.7%** | −32.5% |
| **Final: direction-neutral calibration, capped R** | **−16.2%** | **−19.9%** | **0.0%** (no trades) | **0.0%** |

The train ranking does not predict the holdout ranking (best train variant: −12.7% in
holdout; one of the worst: +53.7%). This is what a strategy with no edge looks like: results
are set by which noisy trades happened to compound. That is also why variants were compared on
the average R of thousands of Trade-tier picks rather than on one equity path.

## What the loop found, iteration by iteration

**Iteration 1: score every candidate.** 248k plans (both sides of every contract at every
scan) scored against real 15m price paths.
- The Trade tier predicted +0.14R and realised +0.003R; predicted 36.6% hit, realised 28.8%.
- The higher the predicted edge, the worse the outcome: picks with predicted EV ≥ 0.2R
  realised **−0.20R** (t = −4.4). The setup backtest is over-fitted to each contract's
  recent history, and picking the best of 9 such estimates selects the most over-fitted.
- Rule-based setups (breakout, momentum, pullback, mean reversion) realised −0.14R per pick
  (t = −5.6). 1h plans lost 0.22R per trade, mostly to costs.

**Iteration 2: learn an edge model.** A 40-feature logistic model, trained walk-forward,
was *worse* than the original out of sample (calibration error 0.058 vs 0.013). It learned
"short everything" in the bear months and paid for it when the market turned.

**Iteration 3: keep only stable effects.** Only seven effects held their sign in all or
nearly all 9 train months: wider stops, liquidity, funding carry (×2), tradfi underperformance,
1-day cross-sectional reversal, and breakout/momentum underperformance. A model on just these
reached about 0R per trade at its best (top 3%: +0.02R). Funding carry, the most stable
one, did not survive as a stand-alone factor test.

**Iteration 4: bracket geometry.** Every stop/target/holding combination (40 tested) loses on
average without selection. Wider stops lose least (costs shrink relative to the stop).
The geometry that maximises hit rate (3 ATR stop, 1.5 ATR target: 61% hit) loses 0.15R per
trade.

**Iteration 5: news, every source.** 148,912 archived items and 410,938 Bluesky posts,
de-duplicated into 53,929 events, market-adjusted against BTC. Screening on train (|t| ≥ 2.5)
then checking the holdout:
- 7 effects passed the train screen; only Bluesky post spikes (−1.8% over 72h in train,
  −1.1% in holdout, t = −1.2) kept their sign. With no real effects, 3-4 would by chance.
- Headline tone (the lexicon score the model tilted on) has no predictive value.
- Delisting, listing, WatcherGuru, The Block, CoinDesk Telegram: strong in train, reversed in holdout.
- FT coverage preceded outperformance in both periods, but it overlaps with stock and
  commodity perps outpacing BTC this year, so it is not counted as a news edge.

**Iteration 6: the AI layer.** 300 random Trade/Watch calls from the holdout months, each with
the exact dossier the live scan would have built at that moment ($0.49 of Gemini 3.1 Flash-Lite):
- Gemini's P(win) Brier 0.199 vs the quant estimate's 0.195; any blend weight made it worse.
- Its probability adjustments were uncorrelated with outcomes (−0.03).
- Its preferred side: 26.0% hit, −0.14R. The side it rejected: 25.5%, −0.15R.
- The replayed dossier lacks the live-only inputs (Binance OI/long-short, CoinGecko, 4chan),
  so this tests a slightly thinner dossier than live.

**Iteration 7: calibration.** Replace the setup's own backtest with what plans of the same
setup and timeframe actually realised, walk-forward:
- Side-aware calibration imported market direction (shorts "won" 42% through March) and lost
  90% when the trend turned.
- Direction-neutral calibration still let the own-history backtest push P(win) up, and the
  picks it pushed to the top realised *below* their group average. Its influence is now capped
  at zero (`slope_cap`), and expected R is capped at the group's realised all-in R.
- Result: the final row of the table.

## The 90% target

The request was to iterate until recommended positions are roughly correct 90% of the time.
That was not reached, and I did not force it, because the replay shows why it conflicts with
the prime directive:
- Hit rate is mostly a property of the bracket, not of skill. A 3-ATR stop with a 1.5-ATR
  target hits 61% of the time on random entries and loses 0.15R per trade. Pushing further
  (wider stop, closer target) would raise the hit rate towards 90% while losing more money.
- Selecting harder does not raise accuracy here. The model's most confident picks were its
  worst (predicted EV ≥ 0.2R: 24% hit, −0.20R).
- What *is* now more accurate is the model's probability statements. Fitted on train only and
  checked on the 80k holdout plans: calibrated P(win) 0.321 vs realised 0.303 (calibration
  error 0.017, vs 0.027 for the original), expected R −0.15 vs realised −0.19. The original
  Trade tier in the holdout predicted 36.4% and realised 23.5% (−0.07R per pick).
  When the calibrated model says there is no edge, that is what the holdout shows.

## Data and limits

- Market data: Kraken 15m/1h/4h/1d candles and hourly funding for all 208 contracts.
  Contracts Kraken has delisted are missing (survivorship bias: results flatter reality).
- Not replayable: Binance/Bybit open interest, long/short and taker data (30-day API limit),
  CoinGecko/CMC trending, Polymarket, the macro calendar, 4chan /biz/ (no searchable archive).
  The replay's positioning score therefore uses Kraken funding only.
- Spreads use one snapshot, floored per asset class. Fees are taker on both legs.
- Google News archive timestamps are day-precision, so those items are only used 24h later.
- The decision model (Jev / Gemini Decision 1) was not replayed: no Typesafe key was
  configured, and its weight is now 0 for the same reason Gemini's is.
- One year, one regime sequence (a falling market into a choppy one). Effects that
  failed here could work in another year; the replay is the way to find out.
