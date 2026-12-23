# Mako

An autonomous trading bot for Kraken Futures perpetuals, with a monitoring dashboard. It runs 24/7 on a
private server and manages the whole futures account: it opens, protects, holds and closes positions itself.

- **Weekly trades** (priority): a daily long/short scan of every Kraken perp contract. Every contract scoring 70 or
  more is opened, as far as the risk caps allow.
- **Sunday trades** (leftover margin only): fade weekend moves over 1% on stock and index perps, closed one hour
  after Monday's New York open.
- **Weekly review**: every Saturday a Claude Code session studies the results and may change the trading rules.
  A fixed gate decides whether its changes go live.

How it works, how to operate it and how to deploy it: **[docs/bot.md](docs/bot.md)**.

```
ssh -N -L 8787:127.0.0.1:8787 teddy@72.62.233.162     # then open http://127.0.0.1:8787
```

Mako started as a branch of Remora, a separate market research tool, and keeps its own copy of the scanner.
The research in `docs/` and the history before December 23, 2026 come from there.

## Honest limits

- No strong edge has been proven. The one-year replay found no robust weekday signal. A 27-day simulated test
  (Nov 24 to Dec 23, 2026) made +1% over 26 trades: "strong" signals averaged +0.37R (n=15), "tactical" ones −0.60R
  (n=11), and higher scores did better, on small samples.
- Sunday rule, one-year backtest: 193 trades, +1.4% per trade after costs, 57% green, worst −11%. Almost all of the profit
  came from Aug–Nov 2026; Nov 2025–Jul 2026 was break-even.
- Stops limit losses, but a gap can fill well past them, and leveraged positions can be liquidated.

## Backtest

`mako/backtest/` replays the model over the past year using only the data that existed at
each moment, and scores every plan against what the market actually did. It is also where the
former weekday scanner (crypto picks, AI analysis, news) was evaluated and dropped: no tested
weekday signal held up out of sample. See `docs/backtest-results.md` and
`docs/model-review.md`.

```
uv run python -m mako.backtest sync                 # Kraken candles (15m/1h/4h/1d) + funding
uv run python -m mako.backtest news                 # archive of every news / social source (slow: hours)
uv run python -m mako.backtest run --label v2 --calibrated
uv run python -m mako.backtest events               # per-source news event study
```

## Development

```
uv sync --extra dev
uv run pytest
```

Layout: `mako/bot/` (engine, broker, policy, guardrails, review gate), `mako/crash/` (the weekly scan),
`mako/weekend_scan.py` and `mako/analysis/weekend.py` (the Sunday rule), `mako/analysis/risk.py` (sizing),
`mako/server.py` and `web/` (dashboard, no build step), `deploy/` (server), `mako/backtest/` plus `mako/model.py`, `mako/llm/` and `mako/sources/` (offline research).
