# Security

Mako holds exchange API keys and places real orders, so please report problems privately:
[open a private report](https://github.com/theodoreiulian/mako/security/advisories/new). Don't use a public issue.

Fixes go into the latest version of `main`.

## If you run Mako

- Turn withdrawals and transfers off on the API key.
- Keep the dashboard on localhost and reach it through an SSH tunnel. It has no login.
- Keep keys in `.env` or `/etc/mako/kraken.env`, never in the repository.
- If a key leaks, delete it at Kraken first.
