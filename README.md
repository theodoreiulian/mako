# Remora

A one-click scanner for **every perpetual contract listed on Kraken Futures**: crypto, xStocks, equities, commodities, indices, FX and pre-IPO. For each one it gathers market data, positioning, news and social chatter, backtests trade setups on the contract's own history, has AI weigh the evidence, then sizes a trade to your capital and ranks everything by expected profit.

```
uv run remora          # opens http://127.0.0.1:8787
```

Click **Scan market**. A full scan takes 1–3 minutes with AI, under a minute without.

## Setup

1. Install [uv](https://docs.astral.sh/uv/) (or use `pip install -e .` in a Python 3.11+ venv).
2. Copy `.env.example` to `.env` and add your keys. Both are optional; keys already exported in your shell are used too.
   - `GEMINI_API_KEY`: per-ticker analysis (Gemini 3.1 Flash-Lite), the live web deep-dive with Google Search, and Gemini Decision 1 when no Jev key is set.
   - `TYPESAFE_API_KEY`: [Jev](https://docs.typesafe.ai), the decision model. When set it replaces Gemini Decision 1 for headline scoring and calibrated probabilities. It costs $0.042 per 1M input tokens, roughly 1–2 cents a scan.
3. `uv run remora`. Settings (capital, margin and leverage limits, risk profile, models, monthly AI budget) are in the **Settings** drawer and saved to `data/settings.json`.

Without keys, the scanner still runs on the quant layer plus scraped data, with keyword-based news sentiment.

## What a scan does

| Stage | What happens |
|---|---|
| Universe | Pulls every `PF_`/`PI_` contract from Kraken's instruments API (208 today). Contracts with an expiry (`FF_`) are excluded. Each gets your platform's max leverage and margin tier (Kraken EU retail is 10x). Contracts your platform can't trade are flagged but still analysed. The footer lists any ticker with data gaps, so nothing goes missing silently. |
| Context | Binance, Bybit and Hyperliquid funding and open interest; CoinGecko markets and trending; CMC most-visited; Fear & Greed; BTC dominance; DefiLlama TVL; Polymarket odds; macro calendar (ForexFactory); US earnings dates (Nasdaq); 12 crypto news RSS feeds; 7 Telegram news channels (WatcherGuru, Wu Blockchain, Whale Alert…); Binance and Upbit listing/delisting notices; the 4chan /biz/ catalog. |
| Ticker data | Kraken candles at 15m/1h/4h/1d. Binance open-interest history, retail and top-trader long/short ratios, taker buy/sell. A per-ticker Google News search (Bing as fallback). Bluesky posts. |
| Quant | Multi-timeframe technicals (EMA stack, RSI, MACD, ADX, ATR, Bollinger squeeze, supertrend, volume, support/resistance) and a positioning read (crowded funding, OI vs price, retail vs top traders). Four setups (trend pullback, breakout on volume, momentum, mean reversion) plus a base rate are backtested on 1h and 4h, both long and short. Each result is shrunk toward the cross-market base rate, because a handful of trades on one coin proves little. |
| Decision model | Jev or Gemini Decision 1 scores each headline for relevance and price impact, social tone and hype, the odds of a serious negative or positive event, and P(target before stop) for both plans. |
| Gemini analysis | Gemini reads the full dossier and writes the thesis, the case for and against, a news read (is it priced in?), catalysts, event risk, invalidation, holding time and a justification, plus its own P(target first) for each side. |
| Web deep-dive | The top 8 candidates get a live Google Search check for anything the feeds missed. This can move the probability by up to ±15 points. |
| Sizing & ranking | Probabilities are blended (50% backtest, 30% Gemini, 20% decision model). Then for both sides: expected value after fees, spread and funding; fractional-Kelly size; leverage chosen so liquidation sits at least 1.6x further away than the stop. Each ticker gets the side with the higher expected value, and tickers are ranked by expected profit in €. |

### Tiers

- **Trade**: positive expected value of at least +0.08R and 0.2% of capital, on a liquid market your platform can trade.
- **Watch**: positive but marginal, or blocked by an AI veto.
- **No edge**: everything else. Most tickers land here most of the time, and that's correct: after costs, most simple setups lose money on average. The cross-market base rates are shown in each scan's summary.

### Sizing rules

- Risk at the stop = Kelly fraction × your risk profile. The default `growth` profile uses ½ Kelly and caps the loss at the stop at 10% of capital; `balanced` and `conservative` are tighter.
- Margin is kept within [min, max] margin (default 20–140 €), leverage within [min, max] (default 2–10x) and the contract's own max.
- **Max loss** = the loss if the stop fills, including fees, spread, adverse funding and some stop slippage. **Worst case** = the whole margin, if price gaps through the stop to liquidation (isolated margin).
- Favourable funding is credited for at most 8 hours, because extreme rates revert fast. Adverse funding is charged for the whole hold.
- The suggested book picks the best trades that fit your capital, skips any >0.8 correlated with a trade already chosen on the same side, and caps the combined stop-loss at 30% of capital.

## Track record

Every Trade or Watch call is journaled. On each scan, or when you click **Re-check open calls**, Remora replays it against real 15-minute candles: target first, stop first (a same-bar touch counts as a loss), or closed at the time limit. The **Track record** view compares predicted and actual win rate. Use it to find out whether the probabilities deserve your money before you size up.

## AI cost

At the defaults, a full scan costs about 0.5 € (≈208 Gemini Flash-Lite calls with low thinking, plus 208 decision calls and 8 grounded deep-dives). Google Search grounding is free up to 5,000 queries a month; a scan uses about 15–25. The header shows month-to-date spend. When a scan would exceed the monthly budget, Gemini is skipped for that scan and the quant + decision layers still run. With Jev instead of Gemini Decision 1 the decision layer costs about 2x less.

## Honest limits

- The probabilities are estimates from recent history plus AI judgement, not guarantees. Watch the Track record calibration.
- Equity, index and commodity perps trade 24/7, but their underlying markets close. Expect gaps at the reopen; the UI flags holds that cross a close.
- Reddit, X and StockTwits block keyless access, so social coverage comes from Bluesky, 4chan /biz/, Telegram and trending lists.
- The scanner never places orders.

## Development

```
uv sync --extra dev
uv run pytest
```

Layout: `remora/sources/` (data collection), `remora/analysis/` (indicators, setups/backtest, positioning, sentiment, risk), `remora/llm/` (Gemini, decision model, prompts), `remora/pipeline.py` (the scan), `remora/server.py` (API + SSE), `web/` (UI, no build step).
