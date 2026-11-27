#!/bin/bash
# Ship the consolidated stack (v2 ledger + monitoring) to svr1 and bring it
# up. Compose must run on the engine host so bind mounts resolve there.
set -e
cd "$(dirname "$0")/../.."
rsync -a --delete --exclude .git --exclude .env ./ svr1:/srv/apps/tenant-ledger-v2/
ssh svr1 'cd /srv/apps/tenant-ledger-v2 && docker compose -f ops/docker-compose.yml up -d --build'
echo
echo "Grafana:    http://<svr1>:3300   (anonymous viewer; admin login for editing)"
echo "Prometheus: http://<svr1>:9190/targets"
echo "Simulator:  http://<svr1>:8220"
echo "Synthetic:  http://<svr1>:9101/metrics"
echo "Ledger API: http://<svr1>:8100/docs"
