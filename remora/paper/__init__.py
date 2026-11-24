"""Paper (mock) Kraken Futures account that trades the Perpetuals scanner's recommendations.

Separate from the app: own ledger in ~/.remora/paper (REMORA_PAPER_DIR), own settings, its scans
are not written to the app's scan history. See remora/paper/engine.py for the execution model
and docs/paper-account.md for how to run and study it.
"""
