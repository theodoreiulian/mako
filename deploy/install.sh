#!/bin/bash
# One-time (and repeatable) server setup. Run as root on the server, from the checkout in /opt/mako/repo.
set -euo pipefail
OWNER=$(stat -c %U /opt/mako/repo)  # the ordinary user who owns the checkout
[ "$OWNER" != root ] || { echo "/opt/mako/repo must belong to an ordinary user, not root" >&2; exit 1; }
cd "$(dirname "$0")"
id mako >/dev/null 2>&1 || useradd --system --home-dir /var/lib/mako --shell /usr/sbin/nologin mako
install -d -m 755 /opt/mako /opt/mako/bin /opt/mako/releases
install -d -m 750 -o mako -g mako /var/lib/mako /var/lib/mako/bot /var/lib/mako/data
chmod 755 /var/lib/mako
install -d -m 700 /etc/mako
[ -f /etc/mako/bot.env ] || { echo "MAKO_BOT_MODE=off" > /etc/mako/bot.env; chmod 600 /etc/mako/bot.env; }
[ -f /etc/mako/kraken.env ] || { : > /etc/mako/kraken.env; chmod 600 /etc/mako/kraken.env; }
[ -x "/home/$OWNER/.local/bin/uv" ] || { echo "install uv for $OWNER first: https://docs.astral.sh/uv/" >&2; exit 1; }
install -m 755 deploy-release weekly-review /opt/mako/bin/
install -m 644 mako-bot.service mako-web.service mako-review.service mako-review.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --quiet mako-bot mako-web
systemctl enable --quiet --now mako-review.timer
echo "installed; mode: $(cat /etc/mako/bot.env)"
