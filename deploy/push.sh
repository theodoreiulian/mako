#!/bin/bash
# Ship the current commit from this computer to the server: ./deploy/push.sh [user@host]
# The server's own history (weekly reviews) must already be merged, so reviews are never overwritten.
set -euo pipefail
HOST=${1:-${REMORA_VPS:-teddy@72.62.233.162}} REPO=/opt/remora/repo
git fetch -q "$HOST:$REPO" live
if ! git merge-base --is-ancestor FETCH_HEAD HEAD; then
  echo "The server has weekly-review commits you don't have. Run: git fetch $HOST:$REPO live && git merge FETCH_HEAD" >&2; exit 1
fi
git push -q "$HOST:$REPO" "+HEAD:refs/heads/incoming"
ssh "$HOST" "git -C $REPO merge -q --ff-only incoming && sudo $REPO/deploy/install.sh && sudo /opt/remora/bin/deploy-release live"
