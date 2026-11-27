#!/bin/bash
# Ship the stack to svr1 and bring it up. Compose must run on the engine
# host so bind mounts resolve there.
set -e
cd "$(dirname "$0")/.."
[ -d ledger ] || ./scripts/fetch-ledger.sh
rsync -a --delete --exclude .git --exclude ledger/.git ./ svr1:/srv/apps/tenant-ledger-ops/
ssh svr1 'cd /srv/apps/tenant-ledger-ops && docker compose up -d --build'
echo
echo "Grafana:    http://<svr1>:3300   (admin / your GRAFANA_ADMIN_PASSWORD, or anonymous viewer)"
echo "Prometheus: http://<svr1>:9190/targets"
echo "Synthetic:  http://<svr1>:9101/metrics"
echo "Ledger API: http://<svr1>:8100/docs"
