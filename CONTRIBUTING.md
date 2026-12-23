# Contributing

Bug fixes, tests, dashboard work, data sources and strategy research are all welcome. For anything large, open an issue
first so we can agree on the approach.

## Set up

```
uv sync --extra dev
uv run pytest
uv run mako --demo     # the dashboard with an invented account
```

You don't need Kraken keys to develop or run the tests. The dashboard is plain JavaScript with no build step: edit the
files in `web/` and reload.

## Strategy changes

Test the idea with `python -m mako.backtest` and include the results in your pull request: the period, the number of
trades, the costs assumed, and how it did on data you didn't tune on. Check
[docs/backtest-results.md](docs/backtest-results.md) first, since many ideas have already been tested there. Results that
don't work out are useful too.

## Safety rules

- Changes to `mako/bot/guardrails.py`, `gate.py`, `broker.py` or `engine.py` need tests and a clear reason.
- Don't add code that withdraws or transfers funds.
- Never commit API keys, account data or server addresses.
