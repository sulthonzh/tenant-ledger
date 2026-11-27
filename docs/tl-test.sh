#!/bin/bash
# Internal dev loop — runs the suite in the svr1 container.
set -e
cd "$(dirname "$0")/.."
rsync -a --exclude .git ./ svr1:/srv/buildwork/tenant-ledger-v2/
exec docker --context svr1 run --rm -v /srv/buildwork/tenant-ledger-v2:/w -w /w tenant-ledger-dev python -m pytest -q "$@"
