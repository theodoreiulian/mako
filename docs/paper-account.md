# Paper account (Perpetuals recommender)

A mock Kraken Futures account, started with 200 EUR, that trades every book the Perpetuals scan
recommends and is valued against the real market. Its purpose is to measure what the
recommender actually earns and to supply losing trades, with their full context, to the next
version of the scanner. It has no UI.

## Separation from the app

- Ledger: `~/.remora/paper/paper.sqlite3` (override with `REMORA_PAPER_DIR`). It sits outside
  the repo, so every checkout and worktree uses the same account.
- Paper scans run `PerpCrashScanner(..., persist=False)`. They are never written to the app's
  scan history, and the app's settings are not read. The account has its own settings
  (`remora.config.Settings` defaults with `capital_eur` set to the paper equity before each
  scan, the same as pressing "Sync capital"). Override them with `paper config key=value`.
- Gemini is used only if `GEMINI_API_KEY` is set in `~/.remora/paper/.env`. Without it, scans
  run quant-only, the same as the app when it has no key.

## Execution model (`remora/paper/engine.py`)

This is the order flow of the scan's **Quick Open** button (`execute_deriv_open`):

| Step | Paper account |
|---|---|
| Entry | Market order for `plan.qty`, filled by walking the live Kraken order book (VWAP). Taker fee 0.05% on the filled notional. |
| Margin | Isolated, `notional / plan.leverage`. Liquidation price is computed from the actual fill and the contract's maintenance margin. |
| Bracket | SL as a stop-market order and TP as a take-profit order, both reduce-only and triggered on the **mark** price, at the plan's absolute prices. If the mark is already through either level, Kraken would reject the bracket, so the trade is skipped and logged. |
| Exit | Rebuilt from Kraken **1m mark candles**, one minute at a time. A bar that opens through a level fills at that bar's open (gap). If one bar touches both stop and target, the stop is assumed first. If the mark opens through the liquidation price, the trade is liquidated and the margin is lost. The exit pays the same slippage against mid that the entry paid. |
| Time stop | At `plan.max_hold_h`, close at market at the trade price (the plan's timeout). Disable with `paper config time_stop=false`. |
| Funding | Kraken's real hourly `fundingRate` for every hour the position is open. Longs pay when the rate is positive. |
| Currency | The deposit stays EUR collateral. PnL, fees and funding settle in USD, as on Kraken multi-collateral. Equity in EUR is `EUR + (USD + unrealized) / EURUSD`. |

Portfolio rules on top of the scan's book: contracts already held are skipped, at most
`max_positions` positions are open in total, margin stays within 90% of equity, and the
combined stop-loss is capped at 30% of equity (open positions count against both limits).
Every skip is recorded with its reason.

Exits are rebuilt from history, so accuracy does not depend on when the tick runs. A Mac that
sleeps through a stop still books it at the right minute. Kraken keeps at least 90 days of 1m
mark history.

## Offline and asleep

The Mac is off the network for hours every day. None of this changes the result:

| Situation | What happens |
|---|---|
| Asleep through ticks | launchd runs the missed tick once on wake. The tick then waits up to 2 min for Kraken to answer, because Wi-Fi is usually still reconnecting. |
| No network at all | The tick records an offline heartbeat and exits 0. The ledger is not touched. |
| Network drops mid-tick | A position whose candles, funding or time-stop price can't be fetched is left exactly as it was, cursors included, and the next tick redoes it from the same minute. A pending shadow stays pending. A failure is never booked as a fact: no "zero funding", no "book too thin", no time stop over minutes that weren't checked. |
| Funding | Booked up to the last hourly rate actually received, so a rate published late, or one missed while offline, is still booked. A close waits up to 2h for the last hour's rate to appear. |
| Scan slot missed | The 16:00 UTC scan runs at the first online tick within `scan_catchup_h` (default 12h) of the slot, even past midnight UTC. After that it is skipped. |
| Asleep or stalled mid-scan | A scan taking more than 20 min of wall-clock time is discarded (status `failed`) and redone, so a book is never traded on prices that are hours old. All order books are fetched before anything is opened: if that fails, nothing opens and the scan is retried. |
| Mark price missing for an open position | No equity snapshot and no scan: equity would otherwise be built on entry prices. |

`report` opens with a health line: last successful tick, failed/offline ticks since then, the
longest gap between equity snapshots, and the code revision that is running.

**Shadow book.** Every strong, tactical and watch recommendation from every scan, traded or
not, is also replayed on 1h bars once its hold window ends (same rules as
`backtest/perp_replay.py`). This answers selection questions that a 4-slot book is too small
to answer on its own.

## Running it

```
uv run python -m remora.paper init --capital 200          # once
uv run python -m remora.paper install-schedule --every 30 # deploy HEAD + launchd tick every 30 min
uv run python -m remora.paper tick [--force-scan]         # settle, resolve shadows, scan once a day (16:00 UTC)
uv run python -m remora.paper report [--json]             # performance and calibration
uv run python -m remora.paper losers                      # worst trades with pillars, flags, AI, regime
uv run python -m remora.paper show <id>                   # one trade: full scan record, plan, cash flows
uv run python -m remora.paper uninstall-schedule
```

`install-schedule` deploys a snapshot of a commit (`--ref`, default `HEAD`; uncommitted
changes are not included) to `~/.remora/paper/runtime/<rev>/`, with its own venv. launchd runs
that venv's python directly. The job therefore does not depend on `uv run`, which may want the
network, or on a worktree that can be deleted or switched to another branch. It also stays off
the iCloud-synced Desktop, whose files macOS may evict and only fetch back when online. After
merging a change to the paper account or the scanner, re-run `install-schedule` from the main
checkout. Logs are in `~/.remora/paper/paper.log`. Each tick line ends with `[code <rev>]`.

## Studying it

`report` compares predictions with outcomes: predicted `p_win` against the target-hit rate,
and predicted `expected_r` against realized R. It slices the results by side, strategy, tier,
exit reason, regime and asset class, for real trades and for the shadow book. Each position
stores the full scan record for its contract (pillars, crash metrics, positioning, catalysts,
AI, flags). Each scan stores its full summary and results (gzip, in `scans`), so any loss can
be traced back to the exact inputs that produced it.

Known simplifications:
- The minute in which the entry happens is not checked for triggers.
- Funding is booked to cash and does not move the isolated liquidation price.
- A liquidation is booked as the loss of the whole margin.
- Shadows use 1h bars and the quoted spread instead of the book.
