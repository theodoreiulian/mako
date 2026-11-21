# Remora model review: first pass

Scope: how Remora picks tickers, sets stops and targets, and sizes margin and leverage.
Goal (the prime directive): maximise compounded return.

Status markers: **[fixed]** changed in this branch and validated in the replay;
**[measured]** quantified by the replay, see `docs/backtest-results.md`; **[open]** not done yet.

## How a recommendation is made today

1. Five rule-based setups (trend pullback, breakout, momentum, mean reversion, plus an
   always-on "baseline") are backtested on each contract's own 1h (79 days) and 4h
   (200 days) history, with a fixed bracket: stop 1.5 ATR, target 3 ATR (2 ATR for mean
   reversion), time limit 24-30 bars.
2. For each side, the active setup with the highest *shrunk* backtest expectancy wins.
   Shrinkage pulls the contract's own result toward the cross-market base rate.
3. P(win) = that backtest win rate, tilted by up to ±6 points from a positioning score
   and a keyword news score.
4. When AI is on, P(win) is blended 50% backtest / 30% Gemini / 20% decision model,
   and is allowed to move up to ±20 points from the backtest.
5. Expected R after fees, spread and funding sets a ½-Kelly risk (growth profile), capped
   at 10% of capital at the stop. Leverage is the highest that keeps liquidation 1.6x
   beyond the stop. Up to 4 positions; combined stop-loss capped at 30% of capital.

## Findings

### Ticker selection and probability estimates

1. **Live signals read the candle that is still forming.** **[fixed]** `setups.evaluate`
   treats a setup as active if it fires on the last bar *or* the one before. The live scan
   downloads the in-progress candle, so "last bar" is a partial bar, while every backtested
   trade used closed bars. Live triggers were therefore partly noise the statistics never
   saw. The scan now drops the forming bar before computing signals, matching the replay.
2. **Winner's curse in setup choice.** **[fixed]** Confirmed: picks with predicted EV ≥ 0.2R
   realised −0.20R. P(win) and expected R now come from the outcome calibration, which caps
   expected R at what plans of the same setup actually realised. Each side takes the maximum of up to 9
   noisy expectancy estimates (4 setups x 2 timeframes + baseline). The maximum of noisy
   estimates is biased upwards, so `expected_r`, EV and the Kelly size come out too high.
   Shrinkage softens this but does not remove it, because all 9 candidates are shrunk toward
   different base rates and the best of them still gets picked.
3. **Hand-set probability blend.** **[fixed]** Replayed on 300 holdout scans, Gemini's P(win)
   scored worse than the quant estimate and every blend weight raised the error; weights are
   now 0 (AI still writes the analysis and its event-risk flags still cut size). The 50/30/20 weights and the ±0.20 AI
   clip were never fitted. With a 2:1 bracket, ±0.20 in P(win) is ±0.6R of expected value,
   several times larger than any edge the setups have, so an uncalibrated LLM can dominate
   sizing. The LLM is also never shown that its probability is being scored.
4. **Hand-set tilts.** **[fixed]** The news tilt is now 0: headline tone did not predict
   direction in a 54k-event study. The positioning tilt stays (only its funding part could be
   replayed, and funding was one of the few stable effects). The positioning and keyword-news tilts (±0.03 per
   unit, ±0.06 total) were set by judgement. The replay measures whether they predict
   anything.
5. **No market regime or cross-sectional information.** **[measured]** BTC regime, cross-sectional
   momentum/reversal, funding carry and Fear & Greed were added as replay features. The
   regime features flipped sign from month to month, and a 40-feature model built on them
   did worse out of sample than the original, so none of them drive live decisions. They
   stay in `analysis/edge.py` and the journal so they can be re-tested on more data.
6. **Positioning data cannot be validated.** **[open]** Binance open-interest, long/short
   and taker data only go back 30 days, so their part of the positioning score cannot be
   backtested. In the replay only Kraken funding feeds the positioning score. The weights on
   OI and long/short stay hand-set; the journal (finding 18) is the way to validate them.
7. **Keyword news scoring is crude.** **[measured]** No source's headline tone predicted
   direction out of sample (see backtest-results.md, iteration 5). "falls", "gains", "surges" in price-recap
   headlines dominate the lexicon score, and those recaps describe moves that already
   happened. The replay checks whether the score adds anything once price features are in.
8. **Survivorship bias.** **[open]** Kraken's API only lists live contracts. Delisted
   perps are missing from both the live cross-market base rate and the replay, so both
   look slightly better than reality.

### Stop loss, target and holding time

9. **One bracket for everything.** **[measured]** 40 brackets re-scored: all lose without
   selection; wider stops lose least. 1h plans are now off (−0.22R per trade on costs), as are
   breakout and momentum setups (negative in 8 of 9 train months). 1.5 ATR stop / 3 ATR target on both 1h and
   4h, for BTC and for 50x-volatility memecoins alike. On 1h bars 1.5 ATR sits inside normal
   noise, and costs (2 x 0.05% taker + spread) are 0.1-0.2R per trade there. The replay
   re-scores every candidate under alternative brackets to find what actually pays.
10. **Support/resistance is computed but unused.** **[open]** `technical.levels` finds swing
    highs and lows, but stops ignore them. A stop just beyond a level is less likely to be
    run than one placed at a fixed ATR multiple.
11. **Exits pay taker fees on both legs.** **[open]** A take-profit can rest as a limit order
    (maker 0.02% vs taker 0.05%). This is a free 0.03% per winning trade. The replay keeps
    taker-on-both-legs to stay conservative.

### Margin, leverage and sizing

12. **Kelly on an inflated edge.** **[fixed]** Findings 2 and 3 inflate P(win), and Kelly
    turns that into oversized positions (replay drawdowns of 80-90%). P(win) and expected R
    now come from the outcome calibration, and sizing defaults to ¼ Kelly with at most 3% of
    capital lost at the stop (was ½ Kelly and 10% on the growth profile).
13. **The minimum position can exceed Kelly.** **[open]** 20 EUR min margin x 2x min
    leverage = 40 EUR minimum notional. On a 200 EUR account a weak signal can still be
    traded bigger than Kelly says. The plan flags this but still trades it.
14. **Leverage itself is handled correctly.** Leverage only changes how much margin is
    locked: risk at the stop is set by notional x stop distance. Choosing the highest
    leverage that keeps liquidation 1.6x beyond the stop is the right rule. The remaining
    risk is a gap through both stop and liquidation, which the replay simulates (gaps fill
    at the bar open; a gap beyond liquidation loses the whole margin).
15. **Correlated positions are sized independently.** **[open]** The book only skips a trade
    that is >0.8 correlated with one already picked on the same side. Four altcoin longs at
    0.7 correlation are close to one 4x-sized bet on "alts up". Portfolio-level Kelly (or
    scaling by the number of effective independent bets) would fix this.

### Process

16. **AI layers cannot be replayed cheaply or cleanly.** Gemini and the decision model would
    cost about 0.5 EUR per historical scan (about 360 EUR for one year at 12h cadence), and
    any date before the model's training cutoff leaks: the model may simply remember what
    happened. They stay in the live scan but their weight is bounded, and the replay
    measures the quant layer they sit on.
17. **The live journal stores outcomes but not the inputs.** **[fixed]** Each journaled call
    now also stores the edge-model feature row, so the model can be refitted on live
    outcomes, not only on replays.

### Financial Times subscription

The FT is valuable for this universe in one specific place: the ~45 non-crypto perps
(xStocks, equities, indices, commodities, FX), where crypto outlets carry little.
Headlines and timestamps are reachable without logging in (dated `site:ft.com` searches),
so the archive and the replay use FT headline flow for every tradfi contract and for
macro topics. The subscription adds full article text. Pulling it automatically means
driving a logged-in browser session, which I have not done unattended. If the headline-level
replay shows FT flow carries signal, full text is the next step.

## The replay (backtest) system

`remora/backtest/` replays the model over the past year. See `docs/backtest-results.md` for
the loop's iterations and numbers, and the module docstrings for the mechanics.

    uv run python -m remora.backtest sync      # Kraken candles (15m/1h/4h/1d) + funding, all contracts
    uv run python -m remora.backtest news      # news + social archive, every source
    uv run python -m remora.backtest run --label base
    uv run python -m remora.backtest report base
