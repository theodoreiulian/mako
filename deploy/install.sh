#!/bin/bash
# One-time (and repeatable) server setup. Run as root on the VPS from the repository checkout.
set -euo pipefail
OWNER=teddy
cd "$(dirname "$0")"
id remora >/dev/null 2>&1 || useradd --system --home-dir /var/lib/remora --shell /usr/sbin/nologin remora
install -d -m 755 /opt/remora /opt/remora/bin /opt/remora/releases
install -d -m 750 -o remora -g remora /var/lib/remora /var/lib/remora/bot /var/lib/remora/data
chmod 755 /var/lib/remora
install -d -m 700 /etc/remora
[ -f /etc/remora/bot.env ] || { echo "REMORA_BOT_MODE=paper" > /etc/remora/bot.env; chmod 600 /etc/remora/bot.env; }
[ -f /etc/remora/kraken.env ] || { : > /etc/remora/kraken.env; chmod 600 /etc/remora/kraken.env; }
[ -x "/home/$OWNER/.local/bin/uv" ] || { echo "install uv for $OWNER first: pipx install uv" >&2; exit 1; }
install -m 755 deploy-release weekly-review /opt/remora/bin/
install -m 644 remora-bot.service remora-web.service remora-review.service remora-review.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --quiet remora-bot remora-web
systemctl enable --quiet --now remora-review.timer
echo "installed; mode: $(cat /etc/remora/bot.env)"
