# Remora

An autonomous trading bot for Kraken Futures perpetuals, with a monitoring dashboard. It runs 24/7 on a
private server and manages the whole futures account: it opens, protects, holds and closes positions itself.

- **Weekly trades** (priority): a daily long/short scan of every Kraken perp contract; entries Monday to Friday.
- **Sunday trades** (leftover margin only): fade weekend moves over 1% on stock and index perps, closed one hour
  after Monday's New York open.
- **Weekly review**: every Saturday a Claude Code session studies the results and may change the trading rules.
  A fixed gate decides whether its changes go live.

How it works, how to operate it and how to deploy it: **[docs/bot.md](docs/bot.md)**.

```
ssh -N -L 8787:127.0.0.1:8787 teddy@72.62.233.162     # then open http://127.0.0.1:8787
```

Run it locally on a simulated account:

```
uv run python -m remora.bot run --mode paper
uv run remora                                         # dashboard at http://127.0.0.1:8787
```

## Honest limits

- No strong edge has been proven. The one-year replay found no robust weekday signal. The 27-day paper account
  (Nov 24 to Dec 23, 2026) made +1% over 26 trades: "strong" signals averaged +0.37R (n=15), "tactical" ones −0.60R
  (n=11), so the bot starts with strong signals only.
- Sunday rule, one-year backtest: 193 trades, +1.4% per trade after costs, 57% green, worst −11%. Almost all of the profit
  came from Aug–Nov 2026; Nov 2025–Jul 2026 was break-even.
- Stops limit losses, but a gap can fill well past them, and leveraged positions can be liquidated.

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

Layout: `remora/bot/` (engine, broker, policy, guardrails, review gate), `remora/crash/` (the weekly scan),
`remora/weekend_scan.py` and `remora/analysis/weekend.py` (the Sunday rule), `remora/analysis/risk.py` (sizing),
`remora/server.py` and `web/` (dashboard, no build step), `deploy/` (server), `remora/backtest/` plus `remora/model.py`, `remora/llm/` and `remora/sources/` (offline research).
