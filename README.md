# Remora

Kraken Futures perpetuals only. Remora has no spot trading. It does two things:

- **Sunday trades**: the weekend reversal on stock and index perps (below).
- **Perpetuals**: a long/short scan of every Kraken perp contract, with per-contract research.

The **Portfolio manager** tab syncs your Kraken Futures account, checks each open perp's
stop, liquidation buffer and edge, and places orders (stop-loss/take-profit, close, flip, swap).

```
uv run remora          # opens http://127.0.0.1:8787
```

Kraken's stock and index perps trade 24/7 while Wall Street is shut. Over the weekend their
price is set by thin, crypto-driven trading; when US futures reopen (Sunday 18:00 New York) and
the NYSE opens on Monday, much of the weekend move reverses. Remora finds the perps that moved
more than 1% since Friday's close and sizes a trade that fades each move.

## How to use it

1. Open Remora on Sunday afternoon (Europe) and click **Check weekend moves**. The page shows
   the timeline for this weekend in your time zone.
2. Open the listed positions at market between the "best time to open" and "window closes"
   times, and set each stop-loss.
3. Close everything one hour after Monday's open, whatever the P&L.

The rule (`remora/analysis/weekend.py`): move > 1% since Friday's 16:00 New York close; enter
Sunday between 12:00 UTC and 17:45 New York; disaster stop at 3x the move; no take-profit; exit
at 10:30 New York on Monday. Weekends next to a NYSE holiday are skipped.

## Setup

1. Install [uv](https://docs.astral.sh/uv/) (or `pip install -e .` in a Python 3.11+ venv).
2. `uv run remora`. No API keys are needed: the Sunday check and the Perpetuals scan only use
   public prices. To use the Portfolio manager, add a Kraken Futures API key in **Settings**
   (read-only to sync, Full Access to place orders; never enable withdrawals).
   Capital, margin and leverage limits and the risk profile are in the **Settings** drawer and
   saved to `data/settings.json`.

### Sizing

- Risk at the stop = Kelly fraction × your risk profile (`growth` = ¼ Kelly, at most 3% of
  capital lost per stop).
- Margin stays within [min, max] margin (default 20–140 €) and leverage within [min, max]
  (default 2–10x) and the contract's own max, with liquidation at least 1.6x further away than
  the stop.
- The book takes the largest moves first, within your margin budget and a 30%-of-capital cap on
  the combined stop-loss.

## Honest limits

- Backtest: 193 trades, +1.4% per trade after costs, 57% green, worst −11%. Almost all of the
  profit came from Aug–Nov 2026; Nov 2025–Jul 2026 was break-even. Start small.
- When several stocks moved together, the positions win or lose together; the page warns you.
- Remora places orders only when you click a trade button, and Dry-Run mode in Settings simulates them.

## Backtest

`remora/backtest/` replays the model over the past year using only the data that existed at
each moment, and scores every plan against what the market actually did. It is also where the
former weekday scanner (crypto picks, AI analysis, news) was evaluated and dropped: no tested
weekday signal held up out of sample. See `docs/backtest-results.md` and
`docs/model-review.md`.

```
uv run python -m remora.backtest sync                 # Kraken candles (15m/1h/4h/1d) + funding
uv run python -m remora.backtest news                 # archive of every news / social source (slow: hours)
uv run python -m remora.backtest run --label v2 --calibrated
uv run python -m remora.backtest events               # per-source news event study
```

## Paper account

`remora/paper/` is a 200 EUR mock Kraken Futures account. It trades the Perpetuals scan's book
the same way Quick Open does (real order-book fills, mark-triggered SL/TP, real funding) and
stores everything needed to study the losses. It runs on a schedule from launchd and has no UI.
See `docs/paper-account.md`.

```
uv run python -m remora.paper report
```

## Development

```
uv sync --extra dev
uv run pytest
```

Layout: `remora/weekend_scan.py` (the Sunday check), `remora/analysis/weekend.py` (the rule),
`remora/analysis/risk.py` (sizing), `remora/server.py` (API), `web/` (UI, no build step),
`remora/backtest/` plus `remora/model.py`, `remora/llm/` and `remora/sources/` (offline research).
