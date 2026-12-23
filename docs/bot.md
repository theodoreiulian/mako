# The trading bot

## What it does

Every 20 seconds the engine (`mako/bot/engine.py`):

1. reads equity, positions and resting orders from Kraken, plus Kraken's own account log;
2. makes its ledger match Kraken. A position it did not open is adopted and managed; one that disappeared is booked
   from the account log with its exact fills, fees and funding;
3. makes sure every position has a full-size, reduce-only stop-loss **resting at Kraken** (and a take-profit where the
   plan has one). If a new position cannot get its stop, it is closed;
4. closes what is due: time limit, Monday exit, reversed signal, or your "Close all";
5. scans when a slot is due, in a separate process, and opens what the policy picks.

| | Weekly trades | Sunday trades |
|---|---|---|
| Source | Perpetuals scan, daily at 16:00 UTC | Weekend reversal on stock and index perps |
| Opens | Monday to Friday, every score of 70 or more | Sunday from 16:10 New York time, before 17:45 |
| Take-profit | yes | no |
| Closes | stop, target, 96–120 h time limit, or the other side scoring over the bar. Scoring over the bar again extends the limit (twice at most) | stop, or Monday 10:30 New York |
| Priority | first | only margin, risk and contracts the weekly trades leave free |

Weekly positions run through the weekend and are never closed for a Sunday trade. Weekends next to a US market
holiday have no Sunday trades. Sunday trades close before Monday's scan, so that scan gets the margin back.

**Every contract that scores 70 or more is opened**, highest score first (`weekly.min_score`; the owner's rule). There is no limit on the
number of positions, and no sector or correlation limit: only the risk and margin caps below can stop one. If margin is short,
the position gets more leverage as long as liquidation stays 1.6x further away than the stop. The scanner caps contracts it blocks for safety
(thin market, extreme volatility, a hack...) at 60, so those never qualify. Of 40 past signals over 70, the average was +0.17R; the
126 over 67 averaged about zero.

**Entries** are immediate-or-cancel limit orders on isolated margin, at most 0.4% past the best price. They are skipped if
the spread is too wide or the price moved more than 0.25R since the scan. An order is never sent twice: if
the connection drops mid-request, the bot looks at the account to see what happened.

**Single stocks** need the Nasdaq earnings calendar. When that feed is down (it refuses the server's address), the weekly
scan does not open single stocks; funds (SPY, QQQ…), index, commodity and crypto contracts, and Sunday trades, are unaffected.

## Limits

`mako/bot/strategy.json` holds the rules; `mako/bot/guardrails.py` holds bounds nothing can exceed, the review included.

| | Now | A review may go as far as |
|---|---|---|
| Equity at risk per trade | 5% | 10% |
| Equity at risk across all stops | 20% | 50% |
| Equity used as margin, at most | 90% | 95% |
| Leverage | 2x to 10x | 10x (Kraken's cap) |
| Score needed to open | 70 | 61 to 90 |
| Loss in 24 hours that stops new trades (lifts by itself) | 8% | 25% |
| Drawdown that stops new trades (needs Resume) | 25% | 50% |

 Deposits and withdrawals do not count as profit or loss.
There is no withdrawal or transfer code anywhere.

## Weekly review

Saturday 09:00 UTC, `deploy/weekly-review`:

1. exports the ledger to plain files (no news text, which strangers write);
2. runs Claude Code with `deploy/review_prompt.md`, as an ordinary user in a sandbox: no sudo, no API keys, no ledger;
3. runs the gate (`mako/bot/gate.py`) from the version that is live, not the edited one. Only scanner, policy, strategy, test
   and report files may change; values must be inside the hard limits; the full test suite and a real scan must pass;
4. commits, deploys, and checks that the bot completes a cycle on the new code. If not, it restores the previous version.

The outcome is on the dashboard's Reviews page. Reports are in `docs/reviews/` on the server's `live` branch.
Besides its own trades, the bot follows **every** signal to its outcome (`shadows`), because a small account trades too
rarely to learn from alone.

## Operating it

```
ssh -N -L 8787:127.0.0.1:8787 you@your-server        # dashboard: http://127.0.0.1:8787
ssh you@your-server
  journalctl -u mako-bot -f                            # engine log
  systemctl status mako-bot mako-web mako-review.timer
  sudo systemctl start mako-review                     # run the review now
  sudo systemctl stop mako-bot                         # stop entirely (stops still rest at Kraken)
```

**Pause** stops new trades and keeps managing open ones. **Close all** sells everything at market and pauses. The dashboard has
no login and listens on the server's loopback only, so SSH is its lock.

Files on the server: `/opt/mako/repo` (branch `live`), `/opt/mako/releases/<commit>` and the `current` link,
`/etc/mako/kraken.env` (API key, root only), `/etc/mako/bot.env` (`MAKO_BOT_MODE=live`; without it the bot refuses to start),
`/var/lib/mako/bot` (ledger).

## Shipping your own changes

```
git config mako.vps you@your-server                                             # once
git fetch you@your-server:/opt/mako/repo live && git merge FETCH_HEAD   # bring in the reviews
./deploy/push.sh                                                              # tests are on you; rolls back if unhealthy
```

The review signs in with the Claude account of the user who owns `/opt/mako/repo` on the server. If that login expires, reviews fail (the
dashboard says so) and trading continues on the current rules. Run `claude auth login` on the server to fix it.
