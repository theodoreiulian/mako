<p align="center">
  <img src="docs/assets/banner.png" alt="Mako, the futures trading bot that rewrites its own rules" width="100%">
</p>

<p align="center">
  <a href="https://github.com/theodoreiulian/mako/actions/workflows/tests.yml"><img src="https://github.com/theodoreiulian/mako/actions/workflows/tests.yml/badge.svg" alt="Tests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-4f86f7" alt="MIT license"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-4f86f7" alt="Python 3.11 or newer">
  <img src="https://img.shields.io/badge/exchange-Kraken%20Futures-4f86f7" alt="Kraken Futures">
</p>

<p align="center">
  <a href="#try-it-in-one-minute">Try the demo</a> ·
  <a href="#run-it-on-your-own-account">Run your own</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="docs/bot.md">Full guide</a> ·
  <a href="CONTRIBUTING.md">Contribute</a>
</p>

Mako trades Kraken Futures on its own, day and night. It scans every perpetual contract, goes long or short, guards
each position with a stop-loss and closes it when the time comes. Then, every Saturday, it hands its results to Claude
Code, which can rewrite the strategy for the week ahead.

![Mako's overview page: account equity, risk in use, the equity curve and open positions](docs/assets/overview.png)

<p align="center"><sub>All screenshots show the built-in demo. The account, trades and results are invented.</sub></p>

## Try it in one minute

You need [uv](https://docs.astral.sh/uv/getting-started/installation/). You don't need a Kraken account or any API keys.

```bash
git clone https://github.com/theodoreiulian/mako.git
cd mako
uv run mako --demo
```

Your browser opens the dashboard with an invented account to click through.

## A shark that never stops swimming

Real makos have to keep moving to breathe. This one has a market to patrol.

### 🦈 It hunts the whole market

Bitcoin, gold, the Nasdaq, single stocks: if Kraken lists a perpetual on it, Mako scores it, long and short, on seven
pillars from positioning to price action. Every contract that scores 70 or more gets opened, as far as the risk caps
allow. You can see each decision and the reason for it.

![The signals page: every contract the scan found, its score, and why the bot opened it or not](docs/assets/signals.png)

### 🧠 It rewrites its own playbook

Every Saturday, Claude Code reads the week's trades, tests its theories against the evidence and edits the strategy
code. It explains itself in a plain-English report, including when the right move is to change nothing.

![The reviews page: weekly reports and the current trading rules with their hard limits](docs/assets/reviews.png)

### 🔒 It can't rewrite the safety rules

The AI proposes, and plain code decides. A gate with no AI in it rejects any edit to the risk limits, the order code or
the gate itself. What's left must pass the full test suite and a real market scan. If the bot isn't healthy on the new
code, the server restores the old version.

### 🛟 Your stops outlive the bot

Each stop-loss rests at Kraken, not in Mako's memory. If the server dies at 3 a.m., your stops are still there. A new
position that can't get its stop is closed.

### 👀 It learns from the ones that got away

Mako follows every signal to its outcome, including the trades it didn't take. Each review gets far more evidence than
the account's own trades could provide.

![The trades page: every closed trade, with results by type, side and exit](docs/assets/trades.png)

## Run it on your own account

> [!WARNING]
> Mako places real, leveraged orders and has no paper-trading mode. It manages the **whole** futures account, including
> positions you opened yourself. Use a separate account with money you can afford to lose.

### 1. Create a Kraken API key

In [Kraken Futures](https://futures.kraken.com), go to **Settings → API** and create a key with:

- **General API:** Full Access
- **Withdrawal API:** No Access

### 2. Choose your limits

Open `mako/bot/strategy.json` and set the `risk` section to suit your account:

| Setting | Default | What it does |
|---|---|---|
| `max_trade_risk_pct` | 5% | Most of the account one trade can lose at its stop |
| `max_open_risk_pct` | 20% | Most it can lose if every stop is hit |
| `leverage_max` | 10x | Highest leverage |
| `margin_min_eur`, `margin_max_eur` | €20, €140 | Margin per trade |
| `daily_loss_halt_pct` | 8% | 24-hour loss that pauses new trades |
| `drawdown_halt_pct` | 25% | Drawdown that stops new trades until you resume |

These defaults are aggressive. Percentages are written as fractions, so 5% is `0.05`.

### 3. Start it

Pick one. Never run two bots on the same account.

<details open>
<summary><b>On your computer</b>: the quickest way to start</summary>

<br>

```bash
cp .env.example .env      # then fill in KRAKEN_FUTURES_API_KEY and KRAKEN_FUTURES_API_SECRET
```

Start the bot in one terminal:

```bash
MAKO_BOT_MODE=live uv run python -m mako.bot run
```

Start the dashboard in another, then open http://127.0.0.1:8787:

```bash
uv run mako
```

The bot only trades while your computer is awake. The weekly AI review needs the server setup.

</details>

<details>
<summary><b>On a Linux server</b>: runs 24/7, with the weekly AI review</summary>

<br>

You need a server with systemd and Python 3.11 or newer, such as Ubuntu 24.04. Log in as an ordinary user with `sudo`,
not as root.

**Install uv and Mako**

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
sudo install -d -o "$USER" /opt/mako /opt/mako/repo
git clone https://github.com/theodoreiulian/mako.git /opt/mako/repo
cd /opt/mako/repo
git switch -c live
sudo ./deploy/install.sh
```

If you changed `strategy.json`, commit it on the `live` branch. Only committed changes are deployed.

**Add your key and arm the bot**

```bash
sudo nano /etc/mako/kraken.env    # KRAKEN_FUTURES_API_KEY=...  and  KRAKEN_FUTURES_API_SECRET=...
sudo nano /etc/mako/bot.env       # MAKO_BOT_MODE=live
```

**Go live**

```bash
sudo /opt/mako/bin/deploy-release live
journalctl -u mako-bot -f         # watch it work
```

**Turn on the weekly review.** Install [Claude Code](https://code.claude.com/docs/en/setup) as the same user and sign in
with `claude auth login`. To run without it, use `sudo systemctl disable --now mako-review.timer`.

**Open the dashboard** from your own computer, then go to http://127.0.0.1:8787:

```bash
ssh -N -L 8787:127.0.0.1:8787 you@your-server
```

</details>

**Pause** stops new trades and keeps managing open ones. **Close all** closes every position at market and pauses the
bot. [docs/bot.md](docs/bot.md) covers daily operation, updates and every rule.

## How it works

```mermaid
flowchart LR
    M[Kraken market data] --> S[Scan and score every perp]
    S --> P[Policy and risk caps]
    P --> B[Orders and stops at Kraken]
    B --> L[Ledger: trades and signals]
    L --> R[Saturday review by Claude Code]
    R --> G{Gate: limits, tests, real scan}
    G -->|pass| D[Deploy, with rollback]
    G -->|fail| K[Keep the current rules]
    D --> S
```

Two strategies share the account:

| | Weekly trades | Sunday trades |
|---|---|---|
| **Idea** | Long or short the highest-scoring contracts | Fade weekend moves over 1% on stock and index perps |
| **Opens** | Monday to Friday, after the 16:00 UTC scan | Sunday afternoon, New York time |
| **Closes** | Stop, target, time limit or reversed signal | Stop, or one hour after Monday's New York open |
| **Priority** | First | Uses only the margin that is left |

<details>
<summary><b>Find your way around the code</b></summary>

<br>

| Path | What's there |
|---|---|
| `mako/bot/` | Engine, broker, policy, hard limits and review gate |
| `mako/crash/` | The scan behind the weekly trades |
| `mako/weekend_scan.py`, `mako/analysis/` | The Sunday strategy, indicators and position sizing |
| `mako/backtest/` | Replay engine and research tools |
| `mako/server.py`, `web/` | Dashboard, with no build step |
| `mako/demo.py` | The invented demo account |
| `deploy/` | Server setup, releases and the weekly review |

</details>

## Test your own ideas

The replay engine steps through a year of market history using only the data available at each moment, then scores every
plan against what happened next.

```bash
uv run python -m mako.backtest sync                 # Kraken candles and funding
uv run python -m mako.backtest news                 # news and social archive (takes hours)
uv run python -m mako.backtest run --label mine --calibrated
```

Past experiments and their results are in [docs/backtest-results.md](docs/backtest-results.md) and
[docs/model-review.md](docs/model-review.md).

## Join in

Have a strategy to test, a data source to add or a bug to squash? Start with [CONTRIBUTING.md](CONTRIBUTING.md), or
[open an issue](https://github.com/theodoreiulian/mako/issues/new/choose). If you like where this is going, a ⭐ helps
other people find it.

## Risk and license

Leveraged futures can lose money fast, and prices can gap past a stop. Mako is experimental software, not financial
advice, and you are responsible for what it does with your account. It isn't affiliated with Kraken or Anthropic.

Released under the [MIT license](LICENSE).
